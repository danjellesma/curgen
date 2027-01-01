"""FOCUS 1.2, written as AWS Data Exports' ``FOCUS_1_2_AWS`` table.

The rows come from the same ledger as every other version, so these tests check
what differs: AWS's columns against CUR 2.0, the provider columns, unsplit host
charges, and that asking for 1.2 leaves the other versions' files alone.
"""

from __future__ import annotations

import functools
import json
from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from curgen.cur2_files import read_cur2_table
from curgen.focus_aws import CARRIER_FIELDS, DISCOUNT_AMOUNT, to_aws_table
from curgen.focus_files import focus_parquet_files, read_focus_table
from curgen.schemas import SUPPORTED_FOCUS_VERSIONS, focus_schema
from tests.cli_helpers import TEACHING_DIR, run_cli, simulate

SPEC_VERSIONS = ("1.4", "1.5")
SCENARIOS = (
    "consolidated_commitments",
    "edp_discount",
    "marketplace",
    "billing_adjustments",
    "support_plans",
)
KUBERNETES = ("--preset", "kubernetes", "--days", "1")
#: CUR 2.0 writes a discount as rows of its own; FOCUS nets it into the charge.
DISCOUNT_TYPES = ("EdpDiscount", "PrivateRateDiscount")


PLAN_SERVICE = "Savings Plans for AWS Compute usage"


def _is_hourly_plan_charge(row: dict[str, Any]) -> bool:
    """Whether a FOCUS 1.2 row is a Savings Plan's hourly fee or unused commitment."""
    return row["x_ServiceCode"] == "ComputeSavingsPlans" and (
        row["ChargeFrequency"] == "Recurring" or row["CommitmentDiscountStatus"] == "Unused"
    )


def _version_flags(versions: tuple[str, ...]) -> list[str]:
    return [part for version in versions for part in ("--focus-version", version)]


def _run(
    source: Path | None,
    output: Path,
    granularity: str,
    versions: tuple[str, ...],
    *,
    split: bool = True,
) -> Path:
    """Run a teaching scenario, or the Kubernetes preset when ``source`` is ``None``."""
    flags = [*_version_flags(versions), "--focus-granularity", granularity]
    if source is None:
        flags.append("--split-cost-allocation" if split else "--no-split-cost-allocation")
        result = run_cli("run", *KUBERNETES, "--output", output, "-q", *flags)
        assert result.code == 0, result.err
        (run_dir,) = output.iterdir()
        return run_dir
    return simulate(source, output, *flags)


def _bytes_by_file(run_dir: Path, versions: tuple[str, ...]) -> dict[str, bytes]:
    return {
        str(path.relative_to(run_dir)): path.read_bytes()
        for version in versions
        for path in focus_parquet_files(run_dir, version=version)
    }


@pytest.fixture(scope="module", params=["hourly", "daily"])
def granularity(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def every_version(tmp_path_factory: pytest.TempPathFactory) -> Callable[[Path | None, str], Path]:
    """Run a source at a granularity with every FOCUS version next to CUR 2.0, once each."""

    @functools.cache
    def run(source: Path | None, granularity: str) -> Path:
        return _run(source, tmp_path_factory.mktemp("aws"), granularity, SUPPORTED_FOCUS_VERSIONS)

    return run


@pytest.fixture(scope="module", params=SCENARIOS)
def run_dir(
    request: pytest.FixtureRequest,
    granularity: str,
    every_version: Callable[[Path | None, str], Path],
) -> Path:
    """A teaching scenario's run in every version."""
    return every_version(TEACHING_DIR / f"{request.param}.yaml", granularity)


@pytest.fixture(scope="module")
def split_run(granularity: str, every_version: Callable[[Path | None, str], Path]) -> Path:
    """A Kubernetes run with split cost allocation on, in every version."""
    return every_version(None, granularity)


def test_schema_and_totals_match_the_other_versions(run_dir: Path) -> None:
    aws = read_focus_table(run_dir, version="1.2")
    spec = read_focus_table(run_dir, version="1.5")
    assert aws.schema.equals(focus_schema("1.2"), check_metadata=False)
    assert aws.num_rows == spec.num_rows > 0
    aws_rows = aws.to_pylist()
    # AWS lists and contracts a Savings Plan's own hourly charges; the others leave them at 0.
    own_charges = [row for row in aws_rows if _is_hourly_plan_charge(row)]
    for column in ("BilledCost", "EffectiveCost", "ListCost", "ContractedCost"):
        exact = float(sum(spec.column(column).to_pylist()))
        if column in ("ListCost", "ContractedCost"):
            exact += sum(row[column] for row in own_charges)
        assert sum(row[column] for row in aws_rows) == pytest.approx(exact, abs=1e-6), column


def test_savings_plan_charges_are_priced_per_hour_as_aws_does(run_dir: Path) -> None:
    """The hourly fee and unused commitment list their own amount, not zero dollars."""
    aws = read_focus_table(run_dir, version="1.2").to_pylist()
    spec = read_focus_table(run_dir, version="1.5").to_pylist()
    plan_rows = [row for row in aws if row["x_ServiceCode"] == "ComputeSavingsPlans"]
    assert {row["ServiceName"] for row in plan_rows} <= {PLAN_SERVICE}
    assert not [row for row in aws if row["ServiceName"] == "AWS Savings Plans"]
    assert not [row for row in spec if row["ServiceName"] == PLAN_SERVICE]

    for row in filter(_is_hourly_plan_charge, aws):
        unused = row["ChargeCategory"] == "Usage"
        net = row["EffectiveCost"] if unused else row["BilledCost"]
        # An unused commitment bills nothing, so only its CommitmentDiscountQuantity,
        # in dollars, still has the amount before the discount.
        gross = (
            row["CommitmentDiscountQuantity"]
            if unused
            else net - sum(amount for _, amount in row["x_Discounts"] or [])
        )
        assert row["CommitmentDiscountStatus"] == ("Unused" if unused else "Used")
        assert row["PricingUnit"] == "Hours"
        assert row["PricingQuantity"] in range(1, 25)
        assert row["ConsumedQuantity"] is row["ConsumedUnit"] is None
        assert row["ListCost"] == pytest.approx(gross, abs=1e-9)
        assert row["ContractedCost"] == pytest.approx(net, abs=1e-9)
        for price, cost in (
            ("ListUnitPrice", "ListCost"),
            ("ContractedUnitPrice", "ContractedCost"),
        ):
            assert row[price] * row["PricingQuantity"] == pytest.approx(row[cost], abs=1e-9)
            assert row[f"PricingCurrency{price}"] == row[price]


def test_a_daily_savings_plan_row_counts_the_hours_it_adds_up(
    every_version: Callable[[Path | None, str], Path],
) -> None:
    """Both charge kinds occur, one hour each, and a day's row covers exactly those hours."""
    source = TEACHING_DIR / "savings_plans.yaml"
    totals = []
    for granularity in ("hourly", "daily"):
        rows = read_focus_table(every_version(source, granularity), version="1.2").to_pylist()
        charges = [row for row in rows if _is_hourly_plan_charge(row)]
        if granularity == "hourly":
            assert {row["PricingQuantity"] for row in charges} == {1.0}
        else:
            assert max(row["PricingQuantity"] for row in charges) == 24.0
        total: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for row in charges:
            key = (row["ChargeCategory"], row["CommitmentDiscountId"])
            total[key][0] += row["PricingQuantity"]
            total[key][1] += row["ListCost"]
        assert {category for category, _ in total} == {"Purchase", "Usage"}
        totals.append(total)
    hourly, daily = totals
    assert hourly.keys() == daily.keys()
    for key, expected in hourly.items():
        assert daily[key] == pytest.approx(expected, abs=1e-6), key


def test_aws_columns_reconcile_with_cur(run_dir: Path) -> None:
    """Every product code and operation carries CUR's cost before the discount.

    Savings Plans are left out: CUR writes covered usage and its negation, where
    FOCUS writes one row with no billed cost.
    """
    cur_costs: dict[tuple[str, str | None], float] = defaultdict(float)
    cur_discount = 0.0
    cur_columns = [
        "line_item_line_item_type",
        "line_item_product_code",
        "line_item_operation",
        "line_item_unblended_cost",
    ]
    for kind, product, operation, cost in zip(
        *(read_cur2_table(run_dir, cur_columns).column(name).to_pylist() for name in cur_columns),
        strict=True,
    ):
        if kind in DISCOUNT_TYPES:
            cur_discount += cost
        elif not kind.startswith("SavingsPlan"):
            # CUR leaves the Support row's operation blank; FOCUS keeps its
            # x_Operation value, so normalize that one product family.
            normalized = operation or ("Support" if str(product).startswith("AWSSupport") else None)
            cur_costs[product, normalized] += cost

    focus_costs: dict[tuple[str, str | None], float] = defaultdict(float)
    focus_discount = 0.0
    for row in read_focus_table(run_dir, version="1.2").to_pylist():
        discount = sum(amount for _, amount in row["x_Discounts"] or [])
        focus_discount += discount
        if "Savings Plan" not in (row["CommitmentDiscountType"] or ""):
            focus_costs[row["x_ServiceCode"], row["x_Operation"]] += row["BilledCost"] - discount

    assert set(focus_costs) == set(cur_costs)
    for key, cost in cur_costs.items():
        assert focus_costs[key] == pytest.approx(cost, abs=1e-5), key
    assert focus_discount == pytest.approx(cur_discount, abs=1e-5)


def test_sku_meter_matches_cur_usage_types(run_dir: Path) -> None:
    """The AWS table names the same meters as CUR, including commitment fees."""
    cur = read_cur2_table(
        run_dir, ["line_item_product_code", "line_item_usage_type", "line_item_line_item_type"]
    )
    expected = {
        (row["line_item_product_code"], row["line_item_usage_type"] or None)
        for row in cur.to_pylist()
        if row["line_item_line_item_type"] not in DISCOUNT_TYPES
    }
    aws = read_focus_table(run_dir, ["x_ServiceCode", "SkuMeter"], version="1.2")
    assert {(row["x_ServiceCode"], row["SkuMeter"]) for row in aws.to_pylist()} == expected


def test_aws_usage_and_purchase_meters(
    granularity: str, every_version: Callable[[Path | None, str], Path]
) -> None:
    """AWS filters by usage type find both instance hours and recurring fees."""
    run = every_version(TEACHING_DIR / "savings_plans.yaml", granularity)
    aws = read_focus_table(run, ["ChargeCategory", "SkuMeter"], version="1.2")
    meters = {(row["ChargeCategory"], row["SkuMeter"]) for row in aws.to_pylist()}
    assert ("Usage", "BoxUsage:t3.medium") in meters
    assert ("Purchase", "ComputeSP:1yrNoUpfront") in meters
    for version in SPEC_VERSIONS:
        labels = read_focus_table(run, ["SkuMeter"], version=version).column("SkuMeter")
        assert {"Compute Usage", "Savings Plan"} <= set(labels.to_pylist())


def test_other_versions_do_not_change(
    granularity: str, every_version: Callable[[Path | None, str], Path], tmp_path: Path
) -> None:
    """Asking for 1.2 as well leaves 1.4 and 1.5 byte-identical, splits included."""
    for name, source in (
        ("commitments", TEACHING_DIR / "consolidated_commitments.yaml"),
        ("kubernetes", None),
    ):
        alone = _run(source, tmp_path / name / "alone", granularity, SPEC_VERSIONS)
        together = every_version(source, granularity)
        expected = _bytes_by_file(alone, SPEC_VERSIONS)
        assert expected
        assert _bytes_by_file(together, SPEC_VERSIONS) == expected


def test_host_charges_are_never_split(split_run: Path, granularity: str, tmp_path: Path) -> None:
    """1.2 is the same file whether or not other versions split, with equal totals."""
    for split in (True, False):
        alone = _run(None, tmp_path / str(split), granularity, ("1.2",), split=split)
        assert _bytes_by_file(split_run, ("1.2",)) == _bytes_by_file(alone, ("1.2",))
        assert "## Split cost allocation" not in (alone / "focus" / "README.md").read_text()

    aws = read_focus_table(split_run, version="1.2")
    spec = read_focus_table(split_run, version="1.5")
    assert spec.column("AllocatedMethodId").null_count < spec.num_rows
    assert aws.num_rows < spec.num_rows
    exact = float(sum(spec.column("BilledCost").to_pylist()))
    assert sum(aws.column("BilledCost").to_pylist()) == pytest.approx(exact, abs=1e-6)


def test_marketplace_names_aws_as_provider_and_the_seller_as_publisher(tmp_path: Path) -> None:
    run = _run(TEACHING_DIR / "marketplace.yaml", tmp_path, "daily", ("1.2", "1.5"))
    rows = read_focus_table(run, version="1.2").to_pylist()
    sellers = {
        name
        for name in read_focus_table(run, version="1.5").column("ServiceProviderName").to_pylist()
        if name != "AWS"
    }
    assert sellers
    assert {row["ProviderName"] for row in rows} == {"AWS"}
    assert {row["PublisherName"] for row in rows} == sellers | {"Amazon Web Services, Inc."}


def test_aws_is_provider_and_its_legal_entity_publishes_its_own_charges(run_dir: Path) -> None:
    """Every charge type names AWS the way AWS's export does, not only usage."""
    aws = read_focus_table(run_dir, version="1.2").to_pylist()
    spec = read_focus_table(run_dir, version="1.5").to_pylist()
    names = {
        (row["ProviderName"], row["PublisherName"])
        for row, spec_row in zip(aws, spec, strict=True)
        if spec_row["ServiceProviderName"] == "AWS"
    }
    assert names == {("AWS", "Amazon Web Services, Inc.")}


def test_readme_explains_the_aws_table_only_when_it_is_written(run_dir: Path) -> None:
    text = (run_dir / "focus" / "README.md").read_text()
    assert "v1.2, v1.4 and v1.5" in text
    assert "`FOCUS_1_2_AWS`" in text


def _rendered(**values: list[Any]) -> pa.Table:
    """A rendered table with only the given columns filled."""
    schema = pa.schema([*focus_schema("1.5"), *CARRIER_FIELDS])
    count = len(next(iter(values.values())))
    return pa.table(
        {
            field.name: pa.array(values.get(field.name, [None] * count), type=field.type)
            for field in schema
        },
        schema=schema,
    )


def test_conversion_rounds_correctly_and_keeps_nulls() -> None:
    """Decimals become the nearest double; a null map stays null, not empty."""
    table = to_aws_table(
        _rendered(
            BilledCost=[Decimal("0.05005"), None],
            Tags=[json.dumps({"team": "web"}), None],
            ServiceProviderName=["AWS", "AWS"],
            InvoiceIssuerName=["Amazon Web Services, Inc."] * 2,
            **{DISCOUNT_AMOUNT: [Decimal("-0.5"), None]},
        ),
        discount_key="edp_discount",
    )
    first, second = table.select(["BilledCost", "Tags", "x_Discounts"]).to_pylist()
    assert first == {
        "BilledCost": 0.05005,
        "Tags": [("team", "web")],
        "x_Discounts": [("edp_discount", -0.5)],
    }
    assert second == {"BilledCost": None, "Tags": None, "x_Discounts": None}


def test_conversion_accepts_an_empty_table() -> None:
    table = to_aws_table(_rendered(BilledCost=[]), discount_key=None)
    assert table.num_rows == 0
    assert table.schema.equals(focus_schema("1.2"))
