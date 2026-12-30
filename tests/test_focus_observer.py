"""Tests for the FOCUS renderer observer, built directly over an interval ledger.

Covers the emitted files per requested spec version, the invariants of a run
without commitments (every cost column equal), bill, zone, unit, name and SKU
columns, and the caveat README that ships with the data. Rules that hold for any
run are in ``test_focus_conformance.py``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.billing_periods import invoice_id_for
from curgen.focus_files import (
    focus_filename,
    focus_parquet_files,
    focus_versions_present,
    manifest_filename,
    read_focus_table,
)
from curgen.focus_names import charge_description
from curgen.models import (
    EBSResource,
    EBSState,
    EC2Resource,
    ELBResource,
    ResourceState,
)
from curgen.observers.focus import (
    _FOCUS_README_FILENAME,
    FocusObserver,
)
from curgen.parquet_writer import ParquetCompression
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    FocusOutputConfig,
    OutputConfig,
    ScenarioConfig,
    SimulationConfig,
)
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
OUTPUT_SPEC = Path(__file__).parent.parent / "docs" / "OUTPUT_FORMAT_SPEC.md"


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
    assert focus_filename("1.4") == "curgen-focus-v1_4.zstd.parquet"
    assert focus_filename("1.5") == "curgen-focus-v1_5.zstd.parquet"
    assert focus_filename("1.5", "snappy") == "curgen-focus-v1_5.snappy.parquet"
    assert manifest_filename("1.4") == "curgen-focus-Manifest-v1_4.json"
    assert manifest_filename("1.5") == "curgen-focus-Manifest-v1_5.json"


def pylist(table: pa.Table, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


class TestEmittedSchemaConformance:
    """The emitted Parquet file must match the pinned FOCUS schema."""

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


class TestChosenCompression:
    """``output.focus.compression`` reaches the writer and the data-file name."""

    def _run(self, output_dir: Path, compression: ParquetCompression | None) -> Path:
        """Write FOCUS 1.4 and 1.5 for one instance; ``None`` keeps the default codec."""
        resource = make_ec2("i-codec")
        world = WorldState(seed=1)
        world.add_resource(resource)
        ledger = ledger_running_window(resource, T0, T0 + timedelta(hours=4))
        scenario = make_scenario()
        if compression is not None:
            scenario.output = OutputConfig(focus=FocusOutputConfig(compression=compression))
        make_observer(output_dir, ledger, world, scenario, versions=["1.4", "1.5"]).finalize()
        return output_dir

    @pytest.mark.parametrize(
        ("compression", "token", "written"),
        [
            (None, "zstd", "ZSTD"),
            ("snappy", "snappy", "SNAPPY"),
            ("gzip", "gzip", "GZIP"),
            ("uncompressed", "uncompressed", "UNCOMPRESSED"),
        ],
    )
    def test_codec_is_written_named_and_documented(
        self, tmp_path: Path, compression: ParquetCompression | None, token: str, written: str
    ) -> None:
        """Parquet metadata, file name, manifest and the documented checklist all agree."""
        run = self._run(tmp_path, compression)
        checklist = OUTPUT_SPEC.read_text(encoding="utf-8").split("## Validation Checklist")[1]
        documented = "focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v<version>.<codec>.parquet"
        assert f"`{documented}`" in checklist
        assert "`<codec>` is the run's `output.focus.compression` (default `zstd`)" in checklist

        for version in ("1.4", "1.5"):
            (data_file,) = focus_parquet_files(run, version)
            expected = (
                documented.replace("YYYY-MM", "2026-01")
                .replace("<version>", version.replace(".", "_"))
                .replace("<codec>", token)
            )
            assert data_file.relative_to(run).as_posix() == expected

            manifest_path = (
                run / "focus/metadata/BILLING_PERIOD=2026-01" / manifest_filename(version)
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert manifest["dataFiles"] == [expected.removeprefix("focus/")]

            metadata = pq.ParquetFile(data_file).metadata
            row_group = metadata.row_group(0)
            codecs = {row_group.column(i).compression for i in range(metadata.num_columns)}
            assert codecs == {written}

    def test_codec_does_not_change_the_data(self, tmp_path: Path) -> None:
        """A snappy run holds exactly the rows of the default run."""
        zstd = read_focus(self._run(tmp_path / "zstd", None))
        snappy = read_focus(self._run(tmp_path / "snappy", "snappy"))
        assert zstd.num_rows == 4
        assert snappy.equals(zstd)

    def test_files_named_without_a_codec_are_still_found(self, tmp_path: Path) -> None:
        """Runs written before the codec was in the name stay readable."""
        run = self._run(tmp_path, None)
        (data_file,) = focus_parquet_files(run, "1.5")
        old_file = data_file.rename(data_file.with_name("curgen-focus-v1_5.parquet"))
        assert focus_parquet_files(run, "1.5") == [old_file]
        assert focus_versions_present(run) == ["1.4", "1.5"]
        assert read_focus(run).num_rows == 4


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
        assert min(billed) > 0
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
        assert pylist(table, "InvoiceId") == [invoice_id_for(42, T0_UTC)] * 2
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

    @pytest.mark.parametrize(
        ("requested", "written", "readme"),
        [
            (None, ["1.5"], "v1.5"),
            (["1.4"], ["1.4"], "v1.4"),
            (["1.5", "1.4"], ["1.4", "1.5"], "v1.4 and v1.5"),
        ],
        ids=["default-is-latest", "older-only", "both"],
    )
    def test_writes_exactly_the_requested_versions(
        self, tmp_path: Path, requested: list[str] | None, written: list[str], readme: str
    ) -> None:
        """Only the requested files appear, and the README names those versions."""
        observer = self._finalize(tmp_path, requested)
        assert observer.versions == tuple(written)
        assert written_versions(tmp_path) == [focus_filename(version) for version in written]
        content = (tmp_path / "focus" / _FOCUS_README_FILENAME).read_text(encoding="utf-8")
        assert readme in content
        for version in set(SUPPORTED_FOCUS_VERSIONS) - set(written):
            assert f"v{version}" not in content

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

    def test_unsupported_version_is_rejected(self, tmp_path: Path) -> None:
        """An explicit unsupported version fails at construction, naming the set."""
        with pytest.raises(ValueError, match="supported: 1.2, 1.4, 1.5"):
            make_observer(
                tmp_path,
                IntervalLedger(),
                WorldState(seed=1),
                versions=["1.6"],
            )


class TestServiceMetadataColumns:
    """Region, zone and unit columns come from the shared FOCUS metadata tables."""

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
        """CUR unit spellings such as Hrs/GB-Mo/IOPS-Mo/GiBps-mo are translated."""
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
            "GiBps-Months",
        }
        assert pylist(table, "ConsumedUnit") == pylist(table, "PricingUnit")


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
        assert (
            pylist(table, "ChargeDescription")
            == [
                "Amazon Elastic Compute Cloud Compute Usage for web-server in US East (N. Virginia)"
            ]
            * 2
        )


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
        assert invoice_ids == {invoice_id_for(42, T0_UTC)}
        invoice_id = invoice_ids.pop()
        assert pylist(table, "InvoiceDetailId") == [
            f"{invoice_id}-{ordinal:08d}" for ordinal in range(1, 7)
        ]

    def test_descriptions_are_computed_once_per_line_item(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Python work follows the number of line items, not the hours they bill."""
        calls: list[str] = []

        def recording(**kwargs: Any) -> str:
            calls.append(kwargs["meter"])
            return charge_description(**kwargs)

        monkeypatch.setattr("curgen.observers.focus.charge_description", recording)
        world = WorldState(seed=1)
        ledger = IntervalLedger()
        for resource in (make_ec2("i-a"), make_ec2("i-b")):
            world.add_resource(resource)
            ledger.record_change(resource, T0)
        ledger.close_all(T0 + timedelta(hours=100))
        make_observer(tmp_path, ledger, world).finalize()

        assert read_focus(tmp_path).num_rows == 200
        assert len(calls) == 2
