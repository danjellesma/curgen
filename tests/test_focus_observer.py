"""Tests for the FOCUS v1.4 renderer observer.

Covers: schema conformance of the emitted Parquet against the pinned FOCUS
v1.4 schema, that no CUR/AWS-vocabulary field (``usage_type``, ``operation``)
leaks into the output or the vendor-neutral resolver's return type, the D-E
thinness invariants (``EffectiveCost == BilledCost``, ``ChargeCategory ==
"Usage"``) on every row, and that the thinness caveat README ships with the
data.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.expansion import get_interval_focus_metadata
from curgen.models import EC2Resource, NATGatewayResource, ResourceState
from curgen.observers.focus import (
    _FOCUS_README_FILENAME,
    FocusObserver,
    write_focus_thinness_readme,
)
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.schemas import focus_v1_4_schema
from curgen.world import WorldState

T0 = datetime(2026, 1, 1, 0, 0, 0)
T0_UTC = T0.replace(tzinfo=UTC)
ACCOUNT_ID = "111122223333"
ACCOUNT_NAME = "Test Account"
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"
FOCUS_RELPATH = Path("focus") / "curgen-focus-v1_4.parquet"

_AWS_VOCAB_SUBSTRINGS = ("usage_type", "usagetype", "operation")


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


def make_scenario(*, seed: int = 42, duration_hours: int = 8) -> ScenarioConfig:
    """Build a minimal in-process scenario for observer construction."""
    return ScenarioConfig(
        company="TestCo",
        seed=seed,
        simulation=SimulationConfig(
            start_date=T0,
            duration_hours=duration_hours,
            accounts=[AccountConfig(id=ACCOUNT_ID, name=ACCOUNT_NAME, regions=[REGION])],
        ),
    )


def make_observer(
    tmp_path: Path,
    ledger: IntervalLedger,
    world: WorldState,
    scenario: ScenarioConfig | None = None,
) -> FocusObserver:
    """Build a FocusObserver over the given world state and ledger."""
    return FocusObserver(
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


def read_focus(tmp_path: Path) -> pa.Table:
    """Read the emitted FOCUS Parquet file for the given output directory."""
    return pq.read_table(tmp_path / FOCUS_RELPATH)


def pylist(table: pa.Table, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


def ec2_hourly_rate(instance_type: str = INSTANCE_TYPE) -> float:
    """Return the on-demand hourly rate for an EC2 instance type."""
    return PricingLoader().get_hourly_price(
        service="ec2", region=REGION, instance_type=instance_type
    )


class TestEmittedSchemaConformance:
    """The emitted Parquet file must match the pinned FOCUS v1.4 schema."""

    def test_emitted_file_matches_pinned_schema(self, tmp_path: Path) -> None:
        """Column names, order, types and nullability mirror focus_v1_4_schema()."""
        resource = make_ec2("i-abc", tags={"team": "a"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.schema.equals(focus_v1_4_schema(), check_metadata=False)
        assert table.num_rows == 3

    def test_empty_ledger_writes_schema_complete_empty_file(self, tmp_path: Path) -> None:
        """Finalizing with no intervals writes a 0-row file with the full schema."""
        make_observer(tmp_path, IntervalLedger(), WorldState(seed=1)).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 0
        assert table.schema.equals(focus_v1_4_schema(), check_metadata=False)

    def test_required_in_scope_columns_are_fully_populated(self, tmp_path: Path) -> None:
        """Every non-nullable pinned FOCUS column has zero nulls on real rows."""
        resource = make_ec2("i-req")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        schema = focus_v1_4_schema()
        required = [field.name for field in schema if not field.nullable]
        assert required
        for name in required:
            assert table.column(name).null_count == 0, name


class TestNoAwsVocabularyLeakage:
    """D0: usage_type/operation (CUR/AWS vocabulary) must never appear here."""

    def test_emitted_columns_contain_no_aws_vocabulary_names(self, tmp_path: Path) -> None:
        """No emitted column name resembles CUR's usage_type/operation fields."""
        resource = make_ec2("i-vocab")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        lowered_names = [name.lower() for name in table.schema.names]
        for name in lowered_names:
            for vocab in _AWS_VOCAB_SUBSTRINGS:
                assert vocab not in name, (name, vocab)

    def test_vendor_neutral_resolver_return_type_excludes_aws_vocabulary(self) -> None:
        """get_interval_focus_metadata's dataclass carries no usage_type/operation field."""
        resource = make_ec2("i-meta")
        ledger = IntervalLedger()
        ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=1))
        interval = ledger.closed_intervals[0]

        meta = get_interval_focus_metadata(interval, PricingLoader())
        field_names = {f.name for f in dataclasses.fields(meta)}
        for vocab in _AWS_VOCAB_SUBSTRINGS:
            assert not any(vocab in name.lower() for name in field_names), (field_names, vocab)

    def test_nat_gateway_resolves_to_distinct_service_identity_from_ec2(self) -> None:
        """NAT Gateway and EC2 share a CUR product code but must differ in FOCUS.

        This is the concrete case the vendor-neutral resolver exists for: it is
        keyed by ``resource_type`` (not CUR's ``product_code``), so services
        that collapse onto the same AWS product code still resolve distinctly.
        """
        ec2 = make_ec2("i-nat-cmp")
        nat = NATGatewayResource(
            id="nat-1",
            account_id=ACCOUNT_ID,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=T0,
            nat_gateway_id="nat-1",
            nat_gateway_arn=f"arn:aws:ec2:{REGION}:{ACCOUNT_ID}:natgateway/nat-1",
            vpc_id="vpc-1",
            subnet_id="subnet-1",
        )
        ec2_ledger = IntervalLedger()
        ec2_ledger.record_change(ec2, T0)
        ec2_ledger.close_all(T0 + timedelta(hours=1))
        nat_ledger = IntervalLedger()
        nat_ledger.record_change(nat, T0)
        nat_ledger.close_all(T0 + timedelta(hours=1))

        pricing = PricingLoader()
        ec2_meta = get_interval_focus_metadata(ec2_ledger.closed_intervals[0], pricing)
        nat_meta = get_interval_focus_metadata(nat_ledger.closed_intervals[0], pricing)
        assert ec2_meta.service_name != nat_meta.service_name


class TestFocusThinnessInvariants:
    """D-E: with no commitments modeled, every row is thin-but-conformant."""

    def test_effective_cost_equals_billed_cost_on_every_row(self, tmp_path: Path) -> None:
        """EffectiveCost == BilledCost == ContractedCost == ListCost, all rows."""
        world = WorldState(seed=1)
        resource_a = make_ec2("i-a")
        resource_b = make_ec2("i-b", instance_type="c5.xlarge")
        world.add_resource(resource_a)
        world.add_resource(resource_b)
        ledger = IntervalLedger()
        for resource in (resource_a, resource_b):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 6
        billed = pylist(table, "BilledCost")
        assert billed == pylist(table, "EffectiveCost")
        assert billed == pylist(table, "ContractedCost")
        assert billed == pylist(table, "ListCost")
        assert billed == pylist(table, "PricingCurrencyEffectiveCost")
        assert any(cost > 0 for cost in billed)

    def test_charge_category_is_always_usage(self, tmp_path: Path) -> None:
        """ChargeCategory is 'Usage' on every row (no commitments modeled)."""
        resource = make_ec2("i-cc")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=4))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 4
        assert set(pylist(table, "ChargeCategory")) == {"Usage"}


class TestBillAndChargeColumns:
    """Bill/charge period columns are populated from the scenario window."""

    def test_billing_period_and_invoice_from_scenario(self, tmp_path: Path) -> None:
        """Billing period mirrors the sim window; invoice id derives from seed."""
        resource = make_ec2("i-bill")
        world = WorldState(seed=1)
        world.add_resource(resource)
        scenario = make_scenario(seed=42, duration_hours=2)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world, scenario).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 2
        assert pylist(table, "BillingPeriodStart") == [T0_UTC, T0_UTC]
        # Calendar month, as in CUR 2.0 (T0 is 2026-01-01).
        assert pylist(table, "BillingPeriodEnd") == [datetime(2026, 2, 1, tzinfo=UTC)] * 2
        assert pylist(table, "InvoiceId") == ["curgen-42-202601"] * 2
        assert pylist(table, "BillingAccountId") == [ACCOUNT_ID] * 2
        assert pylist(table, "BillingCurrency") == ["USD"] * 2
        assert pylist(table, "PricingCurrency") == ["USD"] * 2

    def test_charge_period_matches_hourly_window(self, tmp_path: Path) -> None:
        """ChargePeriodStart/End are hourly [start, end) windows, hour-start semantics."""
        resource = make_ec2("i-cp")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        starts = pylist(table, "ChargePeriodStart")
        ends = pylist(table, "ChargePeriodEnd")
        assert starts == [T0_UTC, T0_UTC + timedelta(hours=1)]
        assert ends == [s + timedelta(hours=1) for s in starts]

    def test_invoice_id_is_deterministic_in_seed(self, tmp_path: Path) -> None:
        """Same seed yields the same invoice ID; a different seed does not."""
        same_seed_a = FocusObserver(
            tmp_path / "a",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=7),
        )
        same_seed_b = FocusObserver(
            tmp_path / "b",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=7),
        )
        other_seed = FocusObserver(
            tmp_path / "c",
            WorldState(seed=1),
            PricingLoader(),
            IntervalLedger(),
            make_scenario(seed=8),
        )
        assert same_seed_a.invoice_id(T0_UTC) == same_seed_b.invoice_id(T0_UTC)
        assert same_seed_a.invoice_id(T0_UTC) != other_seed.invoice_id(T0_UTC)


class TestServiceColumns:
    """Service* columns carry a vendor-neutral identity, not a CUR product code."""

    def test_service_columns_populated_for_ec2(self, tmp_path: Path) -> None:
        """ServiceName/Category/Subcategory are non-empty for a priced resource."""
        resource = make_ec2("i-svc")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert pylist(table, "ServiceName") == ["Amazon Elastic Compute Cloud"]
        assert pylist(table, "ServiceCategory") == ["Compute"]
        assert pylist(table, "ServiceProviderName") == ["AWS"]


class TestThinnessReadme:
    """The D-E caveat statement ships alongside the FOCUS Parquet output."""

    def test_finalize_writes_readme_alongside_parquet(self, tmp_path: Path) -> None:
        """finalize() emits both the Parquet file and the thinness README."""
        resource = make_ec2("i-readme")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        readme_path = tmp_path / "focus" / _FOCUS_README_FILENAME
        assert readme_path.exists()
        content = readme_path.read_text(encoding="utf-8")
        assert "EffectiveCost == BilledCost" in content
        assert "ChargeCategory" in content
        assert "thin" in content.lower()

    def test_write_focus_thinness_readme_is_idempotent(self, tmp_path: Path) -> None:
        """Calling the helper directly writes a readable, non-empty file."""
        path = write_focus_thinness_readme(tmp_path)
        assert path.exists()
        assert path.read_text(encoding="utf-8").strip()
        # second call overwrites cleanly rather than erroring or duplicating
        path2 = write_focus_thinness_readme(tmp_path)
        assert path == path2


class TestUsageHoursHourlyExpansion:
    """Hourly row emission follows the same [start, end) semantics as CUR 2.0."""

    def test_launch_terminate_bills_only_the_active_window(self, tmp_path: Path) -> None:
        """Launch at t0, terminate at t0+5h: exactly 5 hourly rows."""
        resource = make_ec2("i-lt")
        world = WorldState(seed=1)
        world.add_resource(resource)

        ledger = IntervalLedger()
        ledger.record_change(resource, T0)
        terminated = make_ec2("i-lt", state=ResourceState.TERMINATED)
        ledger.record_change(terminated, T0 + timedelta(hours=5))
        ledger.close_all(T0 + timedelta(hours=8))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 5
        rate = ec2_hourly_rate()
        assert sum(float(c) for c in pylist(table, "BilledCost")) == pytest.approx(5 * rate)
        starts = pylist(table, "ChargePeriodStart")
        for i, start in enumerate(starts):
            assert start == T0_UTC + timedelta(hours=i)
        assert max(pylist(table, "ChargePeriodEnd")) == T0_UTC + timedelta(hours=5)
