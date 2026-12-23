"""EC2 pricing by instance type, operating system and tenancy.

The platform attributes are followed from the scenario to the resource, its price
and the Reserved Instances allowed to cover it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import jsonschema
import pytest
from pydantic import ValidationError

from curgen.billing_interval import BillingInterval, extract_billing_key
from curgen.director import FluxDirector
from curgen.expansion import get_interval_line_items
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, resolve_payer_account_ids

ACCOUNT = "123456789012"
REGION = "us-east-1"
T0 = datetime(2024, 1, 1, tzinfo=UTC)


#: One size of every family CURGen's scenarios and docs name, across the instance categories.
_FAMILY_SAMPLES = [
    "t3.micro",
    "t3a.micro",
    "m5.large",
    "m5a.large",
    "m6i.large",
    "m7i.large",
    "c5.large",
    "c5a.large",
    "c6i.large",
    "c7i.large",
    "r5.large",
    "r5a.large",
    "r6i.large",
    "r7i.large",
    "i3.large",
    "i4i.large",
    "d2.xlarge",
    "d3.8xlarge",
    "p3.2xlarge",
    "p4d.24xlarge",
    "p5.48xlarge",
    "g4dn.xlarge",
    "g5.xlarge",
    "inf1.xlarge",
    "inf2.xlarge",
    "trn1.2xlarge",
    "trn1n.32xlarge",
    "x1.16xlarge",
    "x1e.32xlarge",
    "x2idn.32xlarge",
    "x2iedn.32xlarge",
    "z1d.large",
    "hpc7g.4xlarge",
    "a1.large",
    "c6g.large",
    "c7g.large",
    "m6g.large",
    "m7g.large",
    "r6g.large",
    "r7g.large",
]


class TestBundledPrices:
    """Properties of the shipped snapshot that hold across routine price refreshes."""

    def test_every_supported_family_is_priced(self) -> None:
        """A family dropped by an import would silently bill the generic default."""
        prices = PricingLoader()
        for instance_type in _FAMILY_SAMPLES:
            prices.get_hourly_price("ec2", REGION, instance_type)
        assert prices.fallbacks == []

    @pytest.mark.parametrize("family", ["t3", "m5", "m6i", "m7i", "c5", "c6i", "c7i", "r5", "r7i"])
    def test_price_doubles_with_size(self, family: str) -> None:
        """AWS prices these families linearly, so a misaligned import breaks the ratio."""
        prices = PricingLoader()
        large, xlarge, double = (
            prices.get_hourly_price("ec2", REGION, f"{family}.{size}")
            for size in ("large", "xlarge", "2xlarge")
        )
        assert (xlarge, double) == pytest.approx((2 * large, 4 * large))

    @pytest.mark.parametrize(
        ("cheaper", "dearer"),
        [("t3a", "t3"), ("m5a", "m5"), ("c5a", "c5"), ("r5a", "r5"), ("m6g", "m6i")],
    )
    def test_amd_and_graviton_undercut_intel(self, cheaper: str, dearer: str) -> None:
        """Swapped rows between sibling families would pass every other check."""
        prices = PricingLoader()
        assert prices.get_hourly_price("ec2", REGION, f"{cheaper}.large") < prices.get_hourly_price(
            "ec2", REGION, f"{dearer}.large"
        )

    def test_unknown_type_bills_the_default_and_says_so(self) -> None:
        """A typo in an instance type must be visible in the recorded fallbacks."""
        prices = PricingLoader()
        (item,) = prices.price_ec2("ec2", REGION, "z99.super-mega")
        assert item.rate == Decimal("0.10")
        assert [fallback[:2] for fallback in prices.fallbacks] == [("ec2", REGION)]
        assert "z99.super-mega" in prices.fallbacks[0][2]


def _platform_loader(
    tmp_path: Path,
    ec2_region_data: dict[str, Any],
    premiums: dict[str, Any] | None = None,
) -> PricingLoader:
    """Build a loader over a one-region snapshot with the given EC2 entries.

    ``premiums`` is the ``platform_premiums.ec2`` map (operating system -> tenancy ->
    instance type -> USD per hour added to the Linux/Shared rate).
    """
    data: dict[str, Any] = {
        "version": "2.4.0",
        "last_updated": "2026-12-11",
        "services": {"ec2": {REGION: ec2_region_data}},
    }
    if premiums is not None:
        data["platform_premiums"] = {"ec2": premiums}
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data))
    return PricingLoader(pricing_file=path)


class TestEC2PlatformPricing:
    """``price_ec2`` adds the per-type platform premium to the Linux/Shared rate."""

    def test_linux_shared_uses_hourly_price(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path, {"m5.large": {"hourly_price": 0.096}})
        items = loader.price_ec2(region=REGION, instance_type="m5.large")
        assert len(items) == 1
        item = items[0]
        assert (item.usage_type, item.operation, item.unit) == (
            "BoxUsage:m5.large",
            "RunInstances",
            "Hrs",
        )
        assert (item.quantity, item.rate) == (Decimal(1), Decimal("0.096"))
        assert loader.fallbacks == []

    def test_windows_shared_adds_the_type_premium(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Windows",
            tenancy="Shared",
        )
        assert len(items) == 1
        item = items[0]
        assert item.rate == Decimal("0.188")  # 0.096 Linux + 0.092 premium
        assert item.usage_type == "BoxUsage:m5.large"
        assert item.operation == "RunInstances:0002"
        assert item.unit == "Hrs"
        assert loader.fallbacks == []

    def test_premium_is_the_same_in_every_region(self, tmp_path: Path) -> None:
        """The premium is per instance type, so it prices the type in any region."""
        data: dict[str, Any] = {
            "version": "2.4.0",
            "last_updated": "2026-12-11",
            "services": {
                "ec2": {
                    "us-east-1": {"m5.large": {"hourly_price": 0.096}},
                    "eu-west-1": {"m5.large": {"hourly_price": 0.1}},
                }
            },
            "platform_premiums": {"ec2": {"Windows": {"Shared": {"m5.large": 0.092}}}},
        }
        path = tmp_path / "aws_pricing.json"
        path.write_text(json.dumps(data))
        loader = PricingLoader(pricing_file=path)
        assert loader.get_hourly_price("ec2", "eu-west-1", "m5.large") == pytest.approx(0.1)
        assert loader.get_hourly_price("ec2", "eu-west-1", "m5.large", "Windows") == pytest.approx(
            0.192
        )
        assert loader.fallbacks == []

    def test_type_without_a_premium_still_prices_linux(self, tmp_path: Path) -> None:
        """A premium table that lists other types leaves this type on the Linux rate."""
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}, "m6g.large": {"hourly_price": 0.077}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        assert loader.get_hourly_price("ec2", REGION, "m6g.large") == pytest.approx(0.077)
        assert loader.get_hourly_price("ec2", REGION, "m6g.large", "Windows") == pytest.approx(
            0.077
        )
        assert loader.fallbacks == [("ec2", REGION, "m6g.large.platform_premiums.Windows.Shared")]

    @pytest.mark.parametrize(
        ("operating_system", "expected_operation"),
        [
            ("Linux", "RunInstances"),
            ("Windows", "RunInstances:0002"),
            ("RHEL", "RunInstances:0010"),
            ("SUSE", "RunInstances:000g"),
        ],
    )
    def test_operation_follows_operating_system(
        self, tmp_path: Path, operating_system: str, expected_operation: str
    ) -> None:
        """The instance hour carries AWS's platform-specific operation code."""
        loader = _platform_loader(tmp_path, {"m5.large": {"hourly_price": 0.096}})
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system=operating_system,
            tenancy="Shared",
        )
        assert len(items) == 1
        assert items[0].operation == expected_operation

    def test_host_tenancy_always_falls_back(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Linux",
            tenancy="Host",
        )
        assert items[0].rate == Decimal("0.096")
        assert loader.fallbacks == [("ec2", REGION, "m5.large.platform_premiums.Linux.Host")]

    def test_wrappers_accept_platform_arguments(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"RHEL": {"Shared": {"m5.large": 0.104}}},
        )
        assert loader.get_hourly_price(
            "ec2", REGION, "m5.large", operating_system="RHEL", tenancy="Shared"
        ) == pytest.approx(0.2)
        assert loader.price_hourly(
            region=REGION,
            instance_type="m5.large",
            operating_system="RHEL",
            tenancy="Shared",
        )[0].rate == Decimal("0.2")

    def test_schema_platform_premium_shapes(self) -> None:
        """The premium map is top-level, keyed by OS then tenancy then instance type."""
        schema: dict[str, Any] = json.loads(
            (Path(__file__).parent.parent / "pricing" / "aws_pricing.schema.json").read_text()
        )
        validator = jsonschema.Draft202012Validator(
            {"$ref": "#/$defs/platform_premiums", "$defs": schema["$defs"]}
        )

        validator.validate({"ec2": {"Windows": {"Shared": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Ubuntu": {"Shared": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Windows": {"Host": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Windows": {"Shared": {"M5 Large": 0.092}}}})

    def test_schema_ec2_entry_declares_only_the_linux_rate(self) -> None:
        """Per-region entries carry hourly_price alone; platforms is gone."""
        schema: dict[str, Any] = json.loads(
            (Path(__file__).parent.parent / "pricing" / "aws_pricing.schema.json").read_text()
        )
        entry = schema["$defs"]["ec2_entry"]
        assert list(entry["properties"]) == ["hourly_price"]
        assert entry["x-required"] == ["hourly_price"]

    def test_expansion_prices_windows_interval(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        interval = BillingInterval(
            resource_id="i-windows",
            resource_type="ec2",
            account_id=ACCOUNT,
            region=REGION,
            start_time=T0,
            end_time=datetime(2024, 1, 1, 1, tzinfo=UTC),
            key=(ResourceState.RUNNING, ACCOUNT, REGION, "m5.large", "Windows", "Shared"),
            is_billable=True,
        )
        items = get_interval_line_items(interval, loader)
        assert len(items) == 1
        assert items[0].rate == Decimal("0.188")
        assert loader.fallbacks == []


def _scenario(
    *,
    duration_hours: int = 2,
    baseline_resources: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    commitments: list[dict[str, Any]] | None = None,
) -> ScenarioConfig:
    """Build a scenario from the pieces an EC2 platform test varies."""
    raw: dict[str, Any] = {
        "scenario_name": "ec2-platform",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "scripted_events": events or [],
        "commitments": commitments or [],
    }
    if baseline_resources:
        raw["baseline"] = {"resources": baseline_resources}
    return ScenarioConfig.model_validate(raw)


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "run"


def _only_instance(director: FluxDirector) -> EC2Resource:
    (instance,) = director.world.get_all_resources()
    assert isinstance(instance, EC2Resource)
    return instance


class TestScenarioPlatformValidation:
    """Scenario YAML validates and wires the EC2 platform into resources."""

    @pytest.mark.parametrize(
        ("platform", "expected"),
        [
            pytest.param({}, ("Linux", "Shared"), id="default"),
            pytest.param(
                {"operating_system": "Windows", "tenancy": "Dedicated"},
                ("Windows", "Dedicated"),
                id="explicit",
            ),
        ],
    )
    @pytest.mark.parametrize("source", ["baseline", "scripted"])
    def test_platform_reaches_the_resource_and_its_billing_key(
        self, tmp_path: Path, source: str, platform: dict[str, Any], expected: tuple[str, str]
    ) -> None:
        """Unset means Linux/Shared; the billing key carries both so a change re-prices."""
        spec = {"instance_type": "m5.large", **platform}
        if source == "baseline":
            scenario = _scenario(baseline_resources=[{"service": "ec2", **spec}])
        else:
            scenario = _scenario(
                events=[{"hour": 0, "action": "launch_instances", "count": 1, **spec}]
            )
        director = FluxDirector(scenario=scenario, output_dir=_run_dir(tmp_path))
        director.run()

        instance = _only_instance(director)
        assert (instance.operating_system, instance.tenancy) == expected
        assert extract_billing_key(instance) == (
            ResourceState.RUNNING,
            ACCOUNT,
            REGION,
            "m5.large",
            *expected,
        )

    @pytest.mark.parametrize(
        "event",
        [
            {"operating_system": "Ubuntu"},
            {"operating_system": "windows"},
            {"tenancy": "Dedicated Host"},
            {"tenancy": "shared"},
        ],
    )
    def test_invalid_scripted_platform_is_rejected(self, event: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            _scenario(
                events=[
                    {"hour": 0, "action": "launch_instances", "instance_type": "m5.large", **event}
                ]
            )

    @pytest.mark.parametrize(
        "event",
        [
            {"operating_system": "Ubuntu"},
            {"tenancy": "shared"},
        ],
    )
    def test_invalid_baseline_platform_is_rejected(self, event: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            _scenario(baseline_resources=[{"service": "ec2", "instance_type": "m5.large", **event}])

    @pytest.mark.parametrize(
        "overrides",
        [
            {"operating_system": "Ubuntu"},
            {"tenancy": "dedicated"},
        ],
    )
    def test_invalid_reserved_instance_platform_is_rejected(
        self, overrides: dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError):
            _scenario(
                commitments=[
                    {
                        "type": "reserved_instance",
                        "region": REGION,
                        "instance_type": "m5.large",
                        **overrides,
                    }
                ]
            )


def _cur2_rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's CUR 2.0 partitions."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return con.execute(sql.format(p=glob)).fetchall()
    finally:
        con.close()


def _focus_rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's FOCUS partitions."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return con.execute(sql.format(f=glob)).fetchall()
    finally:
        con.close()


def _ground_truth_checkpoints(out: Path) -> list[dict[str, Any]]:
    """Read every hourly checkpoint of a run's ground truth output."""
    records: list[dict[str, Any]] = []
    for path in sorted((out / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return [record for record in records if record.get("event_type") == "hourly_checkpoint"]


#: Six baseline EC2 instances covering the platform matrix the allocator must
#: separate: Linux/Shared, Windows/Shared and Linux/Dedicated, each at
#: ``m5.large`` and ``m5.xlarge``.
_PLATFORM_BASELINE: list[dict[str, Any]] = [
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Linux",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Linux",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Windows",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Windows",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Linux",
        "tenancy": "Dedicated",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Linux",
        "tenancy": "Dedicated",
    },
]


def _platform_ri(name: str, *, operating_system: str, tenancy: str, count: int) -> dict[str, Any]:
    """Build a baseline Reserved Instance with a synthetic discount override."""
    return {
        "type": "reserved_instance",
        "name": name,
        "region": REGION,
        "instance_type": "m5.large",
        "count": count,
        "operating_system": operating_system,
        "tenancy": tenancy,
        "discount_rate": "0.25",
    }


class TestPlatformReservedInstanceMatching:
    """RIs match the platform end to end across CUR 2.0, FOCUS and ground truth."""

    def test_windows_dedicated_and_linux_ri_matching(self, tmp_path: Path) -> None:
        scenario = _scenario(
            baseline_resources=_PLATFORM_BASELINE,
            commitments=[
                # Four Linux/Shared reservations give enough normalized units to
                # cover one m5.large (4) plus one m5.xlarge (8) with headroom.
                _platform_ri("linux", operating_system="Linux", tenancy="Shared", count=4),
                _platform_ri("windows", operating_system="Windows", tenancy="Shared", count=1),
                _platform_ri("dedicated", operating_system="Linux", tenancy="Dedicated", count=1),
            ],
        )
        out = _run_dir(tmp_path)
        director = FluxDirector(scenario=scenario, output_dir=out)
        director.add_observer(
            CUR2Observer(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.add_observer(
            FocusObserver(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.add_observer(
            GroundTruthObserver(
                out,
                director.world,
                director.pricing_loader,
                commitment_ledger=director.commitment_ledger,
                payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            )
        )
        director.run()

        resources = {
            (resource.operating_system, resource.tenancy, resource.instance_type): resource.id
            for resource in director.world.get_all_resources()
            if isinstance(resource, EC2Resource)
        }
        ris = {commitment.name: commitment for commitment in director.commitment_ledger.commitments}
        assert set(ris) == {"linux", "windows", "dedicated"}

        def cur2_coverage(resource_id: str) -> set[tuple[Any, ...]]:
            return set(
                _cur2_rows(
                    out,
                    f"SELECT DISTINCT line_item_line_item_type, reservation_reservation_a_r_n "
                    f"FROM read_parquet('{{p}}') "
                    f"WHERE line_item_resource_id = '{resource_id}' "
                    f"AND line_item_line_item_type IN ('Usage', 'DiscountedUsage')",
                )
            )

        def focus_coverage(resource_id: str) -> set[tuple[Any, ...]]:
            return set(
                _focus_rows(
                    out,
                    f"SELECT DISTINCT PricingCategory, CommitmentDiscountId "
                    f"FROM read_parquet('{{f}}') "
                    f"WHERE ResourceId = '{resource_id}' AND ChargeCategory = 'Usage'",
                )
            )

        # Linux/Shared: the RI size-flexes from m5.large to m5.xlarge.
        linux_large = resources[("Linux", "Shared", "m5.large")]
        linux_xlarge = resources[("Linux", "Shared", "m5.xlarge")]
        assert cur2_coverage(linux_large) == {("DiscountedUsage", ris["linux"].arn)}
        assert cur2_coverage(linux_xlarge) == {("DiscountedUsage", ris["linux"].arn)}
        assert focus_coverage(linux_large) == {("Committed", ris["linux"].arn)}
        assert focus_coverage(linux_xlarge) == {("Committed", ris["linux"].arn)}

        # Windows: the RI covers only the same size, never xlarge or Linux.
        windows_large = resources[("Windows", "Shared", "m5.large")]
        windows_xlarge = resources[("Windows", "Shared", "m5.xlarge")]
        assert cur2_coverage(windows_large) == {("DiscountedUsage", ris["windows"].arn)}
        assert cur2_coverage(windows_xlarge) == {("Usage", None)}
        assert focus_coverage(windows_large) == {("Committed", ris["windows"].arn)}
        assert focus_coverage(windows_xlarge) == {("Standard", None)}

        # Dedicated: the RI covers only the same size, never xlarge or Shared.
        dedicated_large = resources[("Linux", "Dedicated", "m5.large")]
        dedicated_xlarge = resources[("Linux", "Dedicated", "m5.xlarge")]
        assert cur2_coverage(dedicated_large) == {("DiscountedUsage", ris["dedicated"].arn)}
        assert cur2_coverage(dedicated_xlarge) == {("Usage", None)}
        assert focus_coverage(dedicated_large) == {("Committed", ris["dedicated"].arn)}
        assert focus_coverage(dedicated_xlarge) == {("Standard", None)}

        # Ground truth's amortized totals reconcile with CUR 2.0's platform-aware
        # allocation, so a regression in either renderer shows up here.
        gt_amortized = sum(
            float(checkpoint["total_amortized_cost"])
            for checkpoint in _ground_truth_checkpoints(out)
        )
        cur_amortized = _cur2_rows(
            out,
            """
            SELECT coalesce(sum(CASE line_item_line_item_type
                                  WHEN 'Usage' THEN line_item_unblended_cost
                                  WHEN 'DiscountedUsage' THEN reservation_effective_cost
                                  WHEN 'RIFee' THEN reservation_unused_recurring_fee
                                                    + reservation_unused_amortized_upfront_fee_for_billing_period
                                  ELSE 0 END), 0)
            FROM read_parquet('{p}')
            """,
        )[0][0]
        assert abs(gt_amortized - float(cur_amortized)) < 1e-6
