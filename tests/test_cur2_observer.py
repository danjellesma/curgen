"""Tests for the CUR 2.0 renderer observer.

Covers: schema conformance of the emitted Parquet against the pinned CUR 2.0
schema, MAP column types, resource_tags population with underscore-prefixed
internal keys filtered, bill/identity column population, hour-start semantics
across scripted state changes, and a tag-based allocation aggregation over the
emitted Parquet.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pyarrow as pa  # type: ignore[import-untyped]
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer, _with_derived_product_columns, customer_tags
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    SimulationConfig,
)
from curgen.schemas import cur2_in_scope_columns, cur2_schema
from curgen.world import WorldState

T0 = datetime(2026, 1, 1, 0, 0, 0)
T0_UTC = T0.replace(tzinfo=UTC)
ACCOUNT_ID = "111122223333"
ACCOUNT_NAME = "Test Account"
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"
MAP_COLUMNS = ("product", "resource_tags", "cost_category")


def make_ec2(
    resource_id: str,
    *,
    tags: dict[str, str] | None = None,
    state: ResourceState = ResourceState.RUNNING,
    instance_type: str = INSTANCE_TYPE,
) -> EC2Resource:
    """Build an EC2 resource with sensible defaults for observer tests."""
    return EC2Resource(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=REGION,
        state=state,
        created_at=T0,
        instance_type=instance_type,
        launch_time=T0,
        tags=tags or {},
    )


def make_scenario(
    *, seed: int = 42, duration_hours: int = 8, start: datetime = T0
) -> ScenarioConfig:
    """Build a minimal in-process scenario for observer construction."""
    return ScenarioConfig(
        company="TestCo",
        seed=seed,
        simulation=SimulationConfig(
            start_date=start,
            duration_hours=duration_hours,
            accounts=[AccountConfig(id=ACCOUNT_ID, name=ACCOUNT_NAME, regions=[REGION])],
        ),
    )


def make_observer(
    tmp_path: Path,
    ledger: IntervalLedger,
    world: WorldState,
    scenario: ScenarioConfig | None = None,
) -> CUR2Observer:
    """Build a CUR2Observer over the given world state and ledger."""
    return CUR2Observer(
        output_dir=tmp_path,
        world_state=world,
        pricing_loader=PricingLoader(),
        interval_ledger=ledger,
        scenario=scenario or make_scenario(),
    )


def ledger_running_window(resource: EC2Resource, start: datetime, end: datetime) -> IntervalLedger:
    """Record a launch at start and close the interval at end."""
    ledger = IntervalLedger()
    ledger.record_change(resource, start)
    ledger.close_all(end)
    return ledger


def read_cur2(tmp_path: Path) -> pa.Table:
    """Read the emitted CUR 2.0 Parquet file for the given output directory."""
    return read_cur2_table(tmp_path)


def pylist(table: pa.Table, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


def ec2_hourly_rate(instance_type: str = INSTANCE_TYPE) -> float:
    """Return the on-demand hourly rate for an EC2 instance type."""
    return PricingLoader().get_hourly_price(
        service="ec2", region=REGION, instance_type=instance_type
    )


class TestEmittedSchemaConformance:
    """The emitted Parquet file must match the pinned CUR 2.0 schema."""

    def test_emitted_file_matches_pinned_schema(self, tmp_path: Path) -> None:
        """Column names, order, types and nullability mirror cur2_schema()."""
        resource = make_ec2("i-abc", tags={"team": "a"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.schema.equals(cur2_schema(), check_metadata=False)
        assert table.num_rows == 3

    @pytest.mark.parametrize("column", MAP_COLUMNS)
    def test_map_columns_have_pinned_map_types(self, tmp_path: Path, column: str) -> None:
        """MAP columns survive the Parquet round trip as MAP<string, string>."""
        resource = make_ec2("i-map", tags={"team": "a"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        map_type = table.schema.field(column).type
        assert pa.types.is_map(map_type)
        assert map_type.key_type == pa.string()
        assert map_type.item_type == pa.string()

    def test_out_of_scope_columns_stay_in_schema_and_are_null(self, tmp_path: Path) -> None:
        """Every out-of-scope pinned column is present but entirely null."""
        resource = make_ec2("i-oos")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        in_scope = set(cur2_in_scope_columns())
        out_of_scope = [name for name in cur2_schema().names if name not in in_scope]
        assert out_of_scope
        for name in out_of_scope:
            assert table.column(name).null_count == table.num_rows, name
        for prefix in ("reservation_", "savings_plan_", "discount", "capacity_reservation_"):
            assert any(name.startswith(prefix) for name in out_of_scope), prefix

    def test_derived_product_columns_are_populated(self, tmp_path: Path) -> None:
        """The AWS-populated product and pricing columns are derived, not null."""
        resource = make_ec2("i-derived", tags={"team": "platform"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        row = {
            name: pylist(table, name)[0]
            for name in (
                "product_sku",
                "pricing_rate_code",
                "pricing_rate_id",
                "product_instanceSKU",
                "product_instance_family",
                "product_location",
                "product_location_type",
                "product_operation",
                "product_pricing_unit",
                "product_product_family",
                "line_item_availability_zone",
                "line_item_legal_entity",
            )
        }
        assert row["product_sku"] and len(row["product_sku"]) == 16
        assert row["product_sku"] == row["product_sku"].upper()
        assert row["pricing_rate_code"] and row["pricing_rate_id"]
        assert row["product_instanceSKU"]
        assert row["product_instance_family"] == "m5"
        assert row["product_location"] == REGION
        assert row["product_location_type"] == "AWS Region"
        assert row["product_operation"] == "RunInstances"
        assert row["product_pricing_unit"] == "Hrs"
        assert row["product_product_family"] == "Compute Instance"
        assert row["line_item_availability_zone"] == "us-east-1a"
        assert row["line_item_legal_entity"] == "Amazon Web Services, Inc."

        product_map = dict(pylist(table, "product")[0])
        assert product_map["sku"] == row["product_sku"]
        assert product_map["servicecode"] == "AmazonEC2"
        assert product_map["location"] == REGION
        assert product_map["locationType"] == "AWS Region"
        assert product_map["operation"] == "RunInstances"
        assert product_map["usagetype"] == "BoxUsage:m5.large"
        assert product_map["pricingUnit"] == "Hrs"
        assert product_map["productFamily"] == "Compute Instance"
        assert product_map["instanceFamily"] == "m5"
        assert product_map["instanceSKU"] == row["product_instanceSKU"]

    def test_availability_zone_is_limited_to_zonal_products(self) -> None:
        """Regional and global products leave line_item_availability_zone null."""
        frame = pl.DataFrame(
            {
                "product_code": ["AmazonEC2", "AmazonEC2", "AmazonS3"],
                "usage_type": [
                    "BoxUsage:m5.large",
                    "NatGateway-Hours",
                    "TimedStorage-ByteHrs",
                ],
                "operation": ["RunInstances", "CreateNatGateway", "StandardStorage"],
                "region": [REGION, REGION, REGION],
                "instance_type": ["m5.large", "", ""],
                "volume_type": ["", "", "STANDARD_IA"],
                "pricing_unit": ["Hrs", "Hrs", "GB-Mo"],
                "rate": [0.096, 0.045, 0.023],
            }
        )
        derived = _with_derived_product_columns(
            frame, pa.array(["0.0960000000", "0.0450000000", "0.0230000000"])
        )
        assert derived["line_item_availability_zone"].to_list() == [
            "us-east-1a",
            "us-east-1a",
            None,
        ]
        assert derived["product_instance_family"].to_list() == ["m5", None, None]
        assert derived["product_storage_class"].to_list() == [None, None, "Infrequent Access"]
        assert derived["product_product_family"].to_list() == [
            "Compute Instance",
            "NAT Gateway",
            "Storage",
        ]

    def test_empty_ledger_writes_schema_complete_empty_file(self, tmp_path: Path) -> None:
        """Finalizing with no intervals writes a 0-row file with the full schema."""
        make_observer(tmp_path, IntervalLedger(), WorldState(seed=1)).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 0
        assert table.schema.equals(cur2_schema(), check_metadata=False)


class TestResourceTags:
    """resource_tags carries customer tags only — never internal keys."""

    def test_customer_tags_helper_filters_internal_keys(self) -> None:
        """Underscore-prefixed keys are dropped; customer keys survive."""
        resource = make_ec2("i-x", tags={"_cpu": "512", "_memory": "1024", "team": "t"})
        assert customer_tags(resource) == {"team": "t"}
        assert customer_tags(None) == {}

    def test_resource_tags_populated_and_internal_keys_filtered(self, tmp_path: Path) -> None:
        """ECS-style _cpu/_memory smuggling must not leak into resource_tags."""
        resource = make_ec2(
            "i-tag",
            tags={"team": "attribution-a", "env": "prod", "_cpu": "4", "_memory": "16384"},
        )
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 2
        for tags in pylist(table, "resource_tags"):
            assert tags is not None
            assert dict(tags) == {"user_team": "attribution-a", "user_env": "prod"}
            assert all(not key.startswith("_") for key, _ in tags)
        for tags in pylist(table, "tags"):
            assert tags is not None
            assert dict(tags) == {
                "resourceTags/team": "attribution-a",
                "resourceTags/env": "prod",
            }

    def test_untagged_resource_has_null_resource_tags(self, tmp_path: Path) -> None:
        """A resource with no customer tags yields null resource_tags."""
        resource = make_ec2("i-notag", tags={"_cpu": "4"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert pylist(table, "resource_tags") == [None]
        assert pylist(table, "tags") == [None]


class TestBillAndIdentityColumns:
    """bill_*, identity and line-item classification columns are populated."""

    def test_bill_columns_populated_from_scenario(self, tmp_path: Path) -> None:
        """Billing period is the calendar month; payer/invoice/entity/currency are set."""
        resource = make_ec2("i-bill")
        world = WorldState(seed=1)
        world.add_resource(resource)
        scenario = make_scenario(seed=42, duration_hours=2)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world, scenario).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 2
        assert pylist(table, "bill_billing_period_start_date") == [T0_UTC, T0_UTC]
        assert (
            pylist(table, "bill_billing_period_end_date") == [datetime(2026, 2, 1, tzinfo=UTC)] * 2
        )
        assert pylist(table, "bill_payer_account_id") == [ACCOUNT_ID] * 2
        assert pylist(table, "bill_payer_account_name") == [ACCOUNT_NAME] * 2
        assert pylist(table, "bill_invoice_id") == ["curgen-42-202601"] * 2
        assert pylist(table, "bill_billing_entity") == ["AWS"] * 2
        assert pylist(table, "bill_invoicing_entity") == ["AWS"] * 2
        assert pylist(table, "bill_bill_type") == ["Anniversary"] * 2
        assert pylist(table, "line_item_line_item_type") == ["Usage"] * 2
        assert pylist(table, "line_item_currency_code") == ["USD"] * 2
        assert pylist(table, "pricing_currency") == ["USD"] * 2

    def test_identity_columns_populated(self, tmp_path: Path) -> None:
        """Line item IDs are sequential and time intervals are hourly ISO ranges."""
        resource = make_ec2("i-ident")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert pylist(table, "identity_line_item_id") == ["1", "2"]
        assert pylist(table, "identity_time_interval") == [
            "2026-01-01T00:00:00Z/2026-01-01T01:00:00Z",
            "2026-01-01T01:00:00Z/2026-01-01T02:00:00Z",
        ]

    def test_invoice_id_is_deterministic_in_seed(self, tmp_path: Path) -> None:
        """Same seed yields the same invoice ID; a different seed does not."""
        same_seed_a = CUR2Observer(
            tmp_path / "a",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=7),
        )
        same_seed_b = CUR2Observer(
            tmp_path / "b",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=7),
        )
        other_seed = CUR2Observer(
            tmp_path / "c",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=8),
        )
        assert same_seed_a.invoice_id(T0_UTC) == same_seed_b.invoice_id(T0_UTC)
        assert same_seed_a.invoice_id(T0_UTC) != other_seed.invoice_id(T0_UTC)


class TestUsageHoursC1Semantics:
    """Hourly row emission honors hour-start semantics across state changes."""

    def test_launch_terminate_bills_only_the_active_window(self, tmp_path: Path) -> None:
        """Launch at t0, terminate at t0+5h: exactly 5 hourly rows, all pre-terminate."""
        resource = make_ec2("i-lt")
        world = WorldState(seed=1)
        world.add_resource(resource)

        ledger = IntervalLedger()
        ledger.record_change(resource, T0)
        terminated = make_ec2("i-lt", state=ResourceState.TERMINATED)
        ledger.record_change(terminated, T0 + timedelta(hours=5))
        ledger.close_all(T0 + timedelta(hours=8))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 5
        rate = ec2_hourly_rate()
        starts = pylist(table, "line_item_usage_start_date")
        ends = pylist(table, "line_item_usage_end_date")
        for i, (start, end) in enumerate(zip(starts, ends, strict=True)):
            assert start == T0_UTC + timedelta(hours=i)
            assert end == start + timedelta(hours=1)
        assert max(ends) == T0_UTC + timedelta(hours=5)

        costs = pylist(table, "line_item_unblended_cost")
        assert sum(costs) == pytest.approx(5 * rate)
        assert pylist(table, "line_item_unblended_rate") == [f"{rate:.10f}"] * 5
        assert pylist(table, "line_item_product_code") == ["AmazonEC2"] * 5
        assert pylist(table, "line_item_usage_type") == [f"BoxUsage:{INSTANCE_TYPE}"] * 5

    def test_instance_type_change_splits_hourly_rows_per_key(self, tmp_path: Path) -> None:
        """A priced-attribute change closes one interval and opens the next."""
        world = WorldState(seed=1)
        resource = make_ec2("i-split", instance_type=INSTANCE_TYPE)
        world.add_resource(resource)

        ledger = IntervalLedger()
        ledger.record_change(resource, T0)
        resized = make_ec2("i-split", instance_type="c5.xlarge")
        ledger.record_change(resized, T0 + timedelta(hours=2))
        ledger.close_all(T0 + timedelta(hours=8))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 8
        usage_types = pylist(table, "line_item_usage_type")
        assert usage_types.count(f"BoxUsage:{INSTANCE_TYPE}") == 2
        assert usage_types.count("BoxUsage:c5.xlarge") == 6

        m5_rate = ec2_hourly_rate()
        c5_rate = ec2_hourly_rate("c5.xlarge")
        assert sum(pylist(table, "line_item_unblended_cost")) == pytest.approx(
            2 * m5_rate + 6 * c5_rate
        )

    def test_mid_hour_start_drops_the_boundary_hour(self, tmp_path: Path) -> None:
        """A resource starting mid-hour bills nothing for that boundary hour.

        Mirrors a scripted-event resource going pending -> running seconds
        after the hour tick: ground truth's hourly checkpoint snapshots state
        at the boundary itself (before the transition), so that hour is $0.
        A later interval that starts exactly on an hour boundary is billed
        from that boundary onward, unaffected by the mid-hour fix.
        """
        resource = make_ec2("i-midhour")
        world = WorldState(seed=1)
        world.add_resource(resource)

        mid_hour_start = T0 + timedelta(seconds=43)
        ledger = IntervalLedger()
        ledger.record_change(resource, mid_hour_start)
        ledger.close_all(T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        # [00:00:43, 03:00:00) anchors at 01:00, 02:00 -> 2 rows, not 3.
        assert table.num_rows == 2
        starts = pylist(table, "line_item_usage_start_date")
        assert starts == [T0_UTC + timedelta(hours=1), T0_UTC + timedelta(hours=2)]

    def test_boundary_exact_start_bills_its_own_hour(self, tmp_path: Path) -> None:
        """An interval starting exactly on an hour boundary is unaffected."""
        resource = make_ec2("i-onboundary")
        world = WorldState(seed=1)
        world.add_resource(resource)

        ledger = IntervalLedger()
        ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 2
        starts = pylist(table, "line_item_usage_start_date")
        assert starts == [T0_UTC, T0_UTC + timedelta(hours=1)]

    def test_sub_hour_interval_entirely_within_partial_hour_bills_nothing(
        self, tmp_path: Path
    ) -> None:
        """An interval starting and ending within the same partial hour yields zero rows."""
        resource = make_ec2("i-subhour")
        world = WorldState(seed=1)
        world.add_resource(resource)

        ledger = IntervalLedger()
        ledger.record_change(resource, T0 + timedelta(seconds=43))
        ledger.close_all(T0 + timedelta(seconds=50))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 0


class TestTagAllocationAggregation:
    """A tag-based allocation query over the emitted Parquet returns sane totals."""

    def test_duckdb_allocation_totals_per_tag_value(self, tmp_path: Path) -> None:
        """Sum of unblended cost grouped by the 'team' tag matches ground truth."""
        world = WorldState(seed=7)
        resource_a = make_ec2("i-a", tags={"team": "attribution-a", "cost-center": "cc-1"})
        resource_b = make_ec2("i-b", tags={"team": "attribution-b"})
        world.add_resource(resource_a)
        world.add_resource(resource_b)

        ledger = IntervalLedger()
        for resource in (resource_a, resource_b):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_cur2(tmp_path)
        assert table.num_rows == 6

        files = ", ".join(f"'{path}'" for path in cur2_parquet_files(tmp_path))
        connection = duckdb.connect()
        connection.execute(
            f"CREATE VIEW cur2 AS SELECT * FROM read_parquet([{files}], hive_partitioning=false)"
        )
        rows = connection.execute(
            """
            SELECT t.value AS team, SUM(c.line_item_unblended_cost) AS total
            FROM cur2 c, UNNEST(map_extract(c.resource_tags, 'user_team')) AS t(value)
            GROUP BY t.value
            ORDER BY t.value
            """
        ).fetchall()

        rate = ec2_hourly_rate()
        assert rows == [
            ("attribution-a", pytest.approx(3 * rate)),
            ("attribution-b", pytest.approx(3 * rate)),
        ]

        grand_total = connection.execute(
            "SELECT SUM(line_item_unblended_cost) FROM cur2"
        ).fetchone()
        assert grand_total is not None
        assert grand_total[0] == pytest.approx(6 * rate)
