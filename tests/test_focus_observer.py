"""Tests for the FOCUS renderer observer.

Covers: schema conformance of the emitted Parquet against each pinned FOCUS
schema (v1.4 and v1.5), that one run can emit either or both versions with
identical numbers, that no CUR/AWS-vocabulary field (``usage_type``,
``operation``) leaks into the output or the vendor-neutral resolver's return
type, the D-E thinness invariants (``EffectiveCost == BilledCost``,
``ChargeCategory == "Usage"``) on every row, and that the thinness caveat
README ships with the data.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.expansion import get_interval_focus_metadata
from curgen.focus_files import (
    focus_filename,
    focus_parquet_files,
    manifest_filename,
    read_focus_table,
)
from curgen.models import (
    EBSResource,
    EBSState,
    EC2Resource,
    ELBResource,
    NATGatewayResource,
    ResourceState,
)
from curgen.observers.focus import (
    _FOCUS_README_FILENAME,
    FocusObserver,
    write_focus_thinness_readme,
)
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.schemas import SUPPORTED_FOCUS_VERSIONS, focus_schema
from curgen.world import WorldState
from curgen.zones import resolve_availability_zone

T0 = datetime(2026, 1, 1, 0, 0, 0)
T0_UTC = T0.replace(tzinfo=UTC)
ACCOUNT_ID = "111122223333"
ACCOUNT_NAME = "Test Account"
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"
DEFAULT_FOCUS_VERSION = "1.5"
NEW_V1_5_COLUMNS = (
    "AllocatedServiceName",
    "CredentialId",
    "PrincipalId",
    "RequesterDetails",
)

_AWS_VOCAB_SUBSTRINGS = ("usage_type", "usagetype", "operation")


def make_ec2(
    resource_id: str,
    *,
    tags: dict[str, str] | None = None,
    state: ResourceState = ResourceState.RUNNING,
    instance_type: str = INSTANCE_TYPE,
    region: str = REGION,
) -> EC2Resource:
    """Build an EC2 resource with sensible defaults for observer tests."""
    return EC2Resource(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=region,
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
    versions: list[str] | None = None,
) -> FocusObserver:
    """Build a FocusObserver over the given world state and ledger."""
    return FocusObserver(
        output_dir=tmp_path,
        world_state=world,
        pricing_loader=PricingLoader(),
        interval_ledger=ledger,
        scenario=scenario or make_scenario(),
        versions=versions,
    )


def ledger_running_window(resource: EC2Resource, start: datetime, end: datetime) -> IntervalLedger:
    """Record a launch at start and close the interval at end."""
    ledger = IntervalLedger()
    ledger.record_change(resource, start)
    ledger.close_all(end)
    return ledger


def read_focus(tmp_path: Path, version: str = DEFAULT_FOCUS_VERSION) -> pa.Table:
    """Read the emitted FOCUS Parquet partitions for one version."""
    return read_focus_table(tmp_path, version=version)


def written_versions(tmp_path: Path) -> list[str]:
    """FOCUS filenames present under the output directory, sorted."""
    return sorted(path.name for path in (tmp_path / "focus").glob("data/*/*.parquet"))


def test_focus_filename_pins_the_on_disk_names() -> None:
    """The filename helper is the documented on-disk contract for both versions."""
    assert focus_filename("1.4") == "curgen-focus-v1_4.parquet"
    assert focus_filename("1.5") == "curgen-focus-v1_5.parquet"
    assert manifest_filename("1.4") == "curgen-focus-Manifest-v1_4.json"
    assert manifest_filename("1.5") == "curgen-focus-Manifest-v1_5.json"


def pylist(table: pa.Table, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


def ec2_hourly_rate(instance_type: str = INSTANCE_TYPE) -> float:
    """Return the on-demand hourly rate for an EC2 instance type."""
    return PricingLoader().get_hourly_price(
        service="ec2", region=REGION, instance_type=instance_type
    )


class TestEmittedSchemaConformance:
    """The emitted Parquet file must match the pinned FOCUS schema."""

    def test_emitted_file_matches_pinned_schema(self, tmp_path: Path) -> None:
        """Column names, order, types and nullability mirror the default schema."""
        resource = make_ec2("i-abc", tags={"team": "a"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.schema.equals(focus_schema(), check_metadata=False)
        assert table.schema.equals(focus_schema("1.5"), check_metadata=False)
        assert table.num_rows == 3

    def test_empty_ledger_writes_schema_complete_empty_file(self, tmp_path: Path) -> None:
        """Finalizing with no intervals writes one 0-row file with the full schema."""
        make_observer(tmp_path, IntervalLedger(), WorldState(seed=1)).finalize()

        (data_file,) = focus_parquet_files(tmp_path)
        assert data_file.parent.name == "BILLING_PERIOD=2026-01"
        table = read_focus(tmp_path)
        assert table.num_rows == 0
        assert table.schema.equals(focus_schema(), check_metadata=False)

    def test_required_in_scope_columns_are_fully_populated(self, tmp_path: Path) -> None:
        """Every non-nullable pinned FOCUS column has zero nulls on real rows."""
        resource = make_ec2("i-req")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        schema = focus_schema()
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

    def test_nat_gateway_and_ec2_share_the_amazon_ec2_identity(self) -> None:
        """NAT Gateway and EC2 both bill under AmazonEC2, so FOCUS names EC2.

        This is the concrete case the vendor-neutral resolver exists for: it is
        keyed by CUR's ``product_code`` (not ``resource_type``), so the two
        resource types collapse onto the same AWS service, as they do in AWS's
        own FOCUS export.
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
        assert ec2_meta.product_code == nat_meta.product_code == "AmazonEC2"
        assert ec2_meta.service_name == nat_meta.service_name == "Amazon Elastic Compute Cloud"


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
        path = write_focus_thinness_readme(tmp_path, ["1.5"])
        assert path.exists()
        assert path.read_text(encoding="utf-8").strip()
        # second call overwrites cleanly rather than erroring or duplicating
        path2 = write_focus_thinness_readme(tmp_path, ["1.5"])
        assert path == path2


class TestVersionSelection:
    """One run can emit the latest FOCUS version, an older one, or both."""

    def _finalize(self, tmp_path: Path, versions: list[str] | None) -> FocusObserver:
        resource = make_ec2("i-versions", tags={"team": "a"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=3))
        observer = make_observer(tmp_path, ledger, world, versions=versions)
        observer.finalize()
        return observer

    def test_default_writes_only_the_latest_version(self, tmp_path: Path) -> None:
        """A default observer writes v1.5 and nothing else."""
        observer = self._finalize(tmp_path, None)
        assert observer.versions == ("1.5",)
        assert written_versions(tmp_path) == [focus_filename("1.5")]

    def test_single_older_version_writes_only_that_file(self, tmp_path: Path) -> None:
        """versions=["1.4"] writes exactly the v1.4 file."""
        self._finalize(tmp_path, ["1.4"])
        assert written_versions(tmp_path) == [focus_filename("1.4")]

    def test_both_versions_write_one_file_each(self, tmp_path: Path) -> None:
        """versions=["1.4", "1.5"] writes both files, in canonical order."""
        self._finalize(tmp_path, ["1.5", "1.4"])
        assert written_versions(tmp_path) == [
            focus_filename("1.4"),
            focus_filename("1.5"),
        ]

    def test_each_file_matches_its_pinned_schema(self, tmp_path: Path) -> None:
        """Every written file's schema equals its version's pinned schema."""
        self._finalize(tmp_path, list(SUPPORTED_FOCUS_VERSIONS))
        for version in SUPPORTED_FOCUS_VERSIONS:
            table = read_focus(tmp_path, version)
            assert table.schema.equals(focus_schema(version), check_metadata=False), version

    def test_versions_agree_on_rows_and_billed_cost(self, tmp_path: Path) -> None:
        """Projecting twice adds columns, never rows or different costs."""
        self._finalize(tmp_path, list(SUPPORTED_FOCUS_VERSIONS))
        v1_4 = read_focus(tmp_path, "1.4")
        v1_5 = read_focus(tmp_path, "1.5")
        assert v1_4.num_rows == v1_5.num_rows
        assert pylist(v1_4, "BilledCost") == pylist(v1_5, "BilledCost")
        assert pylist(v1_4, "ResourceId") == pylist(v1_5, "ResourceId")

    def test_new_v1_5_columns_are_null(self, tmp_path: Path) -> None:
        """The four Conditional columns 1.5 adds are present and always null."""
        self._finalize(tmp_path, ["1.5"])
        table = read_focus(tmp_path, "1.5")
        assert table.num_rows > 0
        for name in NEW_V1_5_COLUMNS:
            assert table.schema.field(name).nullable is True
            assert table.column(name).null_count == table.num_rows, name

    def test_readme_names_the_versions_written(self, tmp_path: Path) -> None:
        """The caveat README names both versions when both are written."""
        self._finalize(tmp_path, ["1.4", "1.5"])
        content = (tmp_path / "focus" / _FOCUS_README_FILENAME).read_text(encoding="utf-8")
        assert "v1.4 and v1.5" in content

    def test_readme_for_a_single_version(self, tmp_path: Path) -> None:
        """A single-version run names only that version."""
        self._finalize(tmp_path, ["1.4"])
        content = (tmp_path / "focus" / _FOCUS_README_FILENAME).read_text(encoding="utf-8")
        assert "v1.4" in content
        assert "v1.5" not in content

    def test_unsupported_version_is_rejected(self, tmp_path: Path) -> None:
        """An explicit unsupported version fails at construction, naming the set."""
        with pytest.raises(ValueError, match="supported: 1.4, 1.5"):
            make_observer(
                tmp_path,
                IntervalLedger(),
                WorldState(seed=1),
                versions=["1.6"],
            )


class TestServiceMetadataColumns:
    """Region, zone and unit columns come from the shared FOCUS metadata tables."""

    def test_region_name_is_display_value_not_region_id(self, tmp_path: Path) -> None:
        """RegionName is the human-readable name while RegionId stays the code."""
        resource = make_ec2("i-region")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert pylist(table, "RegionId") == [REGION]
        assert pylist(table, "RegionName") == ["US East (N. Virginia)"]

    def test_availability_zone_for_zonal_and_regional_resources(self, tmp_path: Path) -> None:
        """Zonal services report the resolver's zone; regional services stay null."""
        ec2 = make_ec2("i-zonal")
        elb = ELBResource(
            id="elb-regional",
            account_id=ACCOUNT_ID,
            region=REGION,
            state=ResourceState.ACTIVE,
            created_at=T0,
            load_balancer_arn=f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT_ID}:loadbalancer/app/x/1",
            load_balancer_name="regional-alb",
            lb_type="application",
            scheme="internet-facing",
            lcu_hours=10.0,
            dns_name="x.us-east-1.elb.amazonaws.com",
        )
        world = WorldState(seed=1)
        world.add_resource(ec2)
        world.add_resource(elb)
        ledger = IntervalLedger()
        for resource in (ec2, elb):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        by_type: dict[str, set[str | None]] = {}
        for row in table.to_pylist():
            by_type.setdefault(row["ResourceType"], set()).add(row["AvailabilityZone"])
        assert by_type["ec2"] == {resolve_availability_zone("i-zonal", REGION, None)}
        assert by_type["elb"] == {None}

    def test_consumed_and_pricing_units_use_focus_spelling(self, tmp_path: Path) -> None:
        """CUR unit spellings such as Hrs/GB-Mo/IOPS-Mo/MBps-Mo are translated."""
        ec2 = make_ec2("i-units")
        ebs = EBSResource(
            id="vol-units",
            account_id=ACCOUNT_ID,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=T0,
            volume_type="gp3",
            size_gb=100,
            iops=4000,
            throughput=200,
            ebs_state=EBSState.IN_USE,
        )
        world = WorldState(seed=1)
        world.add_resource(ec2)
        world.add_resource(ebs)
        ledger = IntervalLedger()
        for resource in (ec2, ebs):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert set(pylist(table, "ConsumedUnit")) == {
            "Hours",
            "GB-Months",
            "IOPS-Months",
            "MBps-Months",
        }
        assert pylist(table, "ConsumedUnit") == pylist(table, "PricingUnit")
        for row in table.to_pylist():
            assert row["ConsumedUnit"] not in {"Hrs", "GB-Mo", "IOPS-Mo", "MBps-Mo"}


class TestResourceIdentityColumns:
    """ResourceName and ChargeDescription are human-facing, never ID echoes."""

    def test_resource_name_comes_from_name_tag_or_is_null(self, tmp_path: Path) -> None:
        """A Name tag yields a display name; no tag means null, never the ID."""
        named = make_ec2("i-named", tags={"Name": "web-server"})
        unnamed = make_ec2("i-unnamed")
        world = WorldState(seed=1)
        world.add_resource(named)
        world.add_resource(unnamed)
        ledger = IntervalLedger()
        for resource in (named, unnamed):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        names = dict(zip(pylist(table, "ResourceId"), pylist(table, "ResourceName"), strict=True))
        assert names["i-named"] == "web-server"
        assert names["i-unnamed"] is None
        for resource_id, name in names.items():
            assert name != resource_id

    def test_resource_name_uses_model_name_field_for_named_services(self, tmp_path: Path) -> None:
        """ELB's user-assigned name becomes ResourceName."""
        elb = ELBResource(
            id="elb-named",
            account_id=ACCOUNT_ID,
            region=REGION,
            state=ResourceState.ACTIVE,
            created_at=T0,
            load_balancer_arn=f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT_ID}:loadbalancer/app/x/1",
            load_balancer_name="my-alb",
            lb_type="application",
            scheme="internet-facing",
            lcu_hours=5.0,
            dns_name="x.us-east-1.elb.amazonaws.com",
        )
        world = WorldState(seed=1)
        world.add_resource(elb)
        ledger = ledger_running_window(elb, T0, T0 + timedelta(hours=1))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert set(pylist(table, "ResourceName")) == {"my-alb"}

    def test_charge_description_is_never_null_and_names_the_region(self, tmp_path: Path) -> None:
        """Every row gets a description built from service, meter and region."""
        resource = make_ec2("i-desc", tags={"Name": "web-server"})
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        descriptions = pylist(table, "ChargeDescription")
        assert len(descriptions) == 2
        for description in descriptions:
            assert description
            assert "Amazon Elastic Compute Cloud" in description
            assert "Compute Usage" in description
            assert "US East (N. Virginia)" in description
            assert "web-server" in description


class TestSkuIdentityColumns:
    """SkuId/SkuMeter/SkuPriceId/SkuPriceDetails give vendor-neutral SKU identity."""

    def test_sku_columns_populated_for_ec2(self, tmp_path: Path) -> None:
        """Every row carries a meter, a stable SKU ID and parsed price details."""
        resource = make_ec2("i-sku")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert set(pylist(table, "SkuMeter")) == {"Compute Usage"}
        sku_ids = pylist(table, "SkuId")
        sku_price_ids = pylist(table, "SkuPriceId")
        assert all(sku_id.startswith("SKU-") for sku_id in sku_ids)
        assert all(price_id.startswith("SKUPRICE-") for price_id in sku_price_ids)
        # One component, one price entry: every hourly row is the same SKU.
        assert len(set(sku_ids)) == 1
        assert len(set(sku_price_ids)) == 1

        details = [json.loads(raw) for raw in pylist(table, "SkuPriceDetails")]
        assert len({json.dumps(entry, sort_keys=True) for entry in details}) == 1
        assert details[0]["InstanceType"] == INSTANCE_TYPE
        assert details[0]["x_Meter"] == "Compute Usage"
        assert details[0]["x_Service"] == "ec2"
        assert details[0]["x_Region"] == REGION

    def test_same_functionality_across_regions_shares_sku_not_price(self, tmp_path: Path) -> None:
        """SkuId ignores region/price; SkuPriceId is region- and price-specific."""
        east = make_ec2("i-east", region="us-east-1")
        west = make_ec2("i-west", region="us-west-2")

        east_world = WorldState(seed=1)
        east_world.add_resource(east)
        make_observer(
            tmp_path / "east",
            ledger_running_window(east, T0, T0 + timedelta(hours=1)),
            east_world,
        ).finalize()

        west_world = WorldState(seed=1)
        west_world.add_resource(west)
        make_observer(
            tmp_path / "west",
            ledger_running_window(west, T0, T0 + timedelta(hours=1)),
            west_world,
        ).finalize()

        east_row = read_focus(tmp_path / "east").to_pylist()[0]
        west_row = read_focus(tmp_path / "west").to_pylist()[0]
        assert east_row["SkuId"] == west_row["SkuId"]
        assert east_row["SkuPriceId"] != west_row["SkuPriceId"]
        assert east_row["RegionId"] != west_row["RegionId"]

    def test_sku_price_details_are_consistent_per_sku_price_id(self, tmp_path: Path) -> None:
        """Every SkuPriceId always carries the same JSON details object."""
        ec2 = make_ec2("i-details")
        ebs = EBSResource(
            id="vol-details",
            account_id=ACCOUNT_ID,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=T0,
            volume_type="gp3",
            size_gb=100,
            iops=4000,
            throughput=200,
            ebs_state=EBSState.IN_USE,
        )
        world = WorldState(seed=1)
        world.add_resource(ec2)
        world.add_resource(ebs)
        ledger = IntervalLedger()
        for resource in (ec2, ebs):
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=2))
        make_observer(tmp_path, ledger, world).finalize()

        details_by_price_id: dict[str, set[str]] = {}
        for row in read_focus(tmp_path).to_pylist():
            assert row["SkuPriceDetails"] is not None
            parsed = json.loads(row["SkuPriceDetails"])
            assert isinstance(parsed, dict)
            assert parsed["x_Meter"]
            details_by_price_id.setdefault(row["SkuPriceId"], set()).add(
                json.dumps(parsed, sort_keys=True)
            )
        assert details_by_price_id
        for sku_price_id, variants in details_by_price_id.items():
            assert len(variants) == 1, (sku_price_id, variants)


class TestChunkedRendering:
    """Rendering a period in several chunks must not reset the detail-ID sequence."""

    def test_invoice_detail_ids_stay_unique_across_chunks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A forced 2-row render chunk still yields one unique ID sequence."""
        monkeypatch.setattr("curgen.observers.focus._RENDER_CHUNK_ROWS", 2)
        world = WorldState(seed=1)
        resources = [make_ec2("i-a"), make_ec2("i-b")]
        ledger = IntervalLedger()
        for resource in resources:
            world.add_resource(resource)
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=3))
        make_observer(tmp_path, ledger, world).finalize()

        table = read_focus(tmp_path)
        assert table.num_rows == 6
        invoice_ids = set(pylist(table, "InvoiceId"))
        assert invoice_ids == {"curgen-42-202601"}
        invoice_id = invoice_ids.pop()
        assert pylist(table, "InvoiceDetailId") == [
            f"{invoice_id}-{ordinal:08d}" for ordinal in range(1, 7)
        ]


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
