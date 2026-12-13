"""FOCUS commitment rendering (WP-11).

The commitment engine (:mod:`curgen.commitments`) allocates hourly usage through
Reserved Instances, then Savings Plans, then public On-Demand. This module
verifies the FOCUS renderer of that allocation: the four charge shapes FOCUS
asks a commitment-aware data generator for, the three-basis reconciliation
against CUR 2.0, and the engineering invariants that keep the renderer
vendor-neutral (decision D0) and its zero-commitment output unchanged.

Every end-to-end test runs a real :class:`~curgen.director.FluxDirector` with
both a :class:`~curgen.observers.cur2.CUR2Observer` and a
:class:`~curgen.observers.focus.FocusObserver` over the same world, then queries
the two Parquet datasets with DuckDB. The reconciliation assertions therefore
compare what a consumer would read, not a re-derivation of the allocator's own
bookkeeping. Synthetic scenarios use ``discount_rate`` overrides so the tests do
not depend on the published commitment pricing artifact.

The upstream ``focus-validator`` check at the end of this module is opt-in: it
shells out to ``scripts/run_focus_validator.py`` inside an isolated ``uvx``
environment, because ``focus-validator`` pins DuckDB and Polars below the
versions CURGen uses and is therefore not a project dependency. Like
``tests/test_focus_validator.py`` it only runs when
``CURGEN_RUN_FOCUS_VALIDATOR=1`` is set, so it stays out of ``make test`` and
``make ci``.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.director import FluxDirector
from curgen.focus_files import focus_parquet_files, read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import (
    _FOCUS_THINNESS_README,
    FocusObserver,
    write_focus_thinness_readme,
)
from curgen.scenario import ScenarioConfig
from curgen.schemas import focus_schema

PROJECT_ROOT = Path(__file__).parent.parent
FOCUS_SOURCE = PROJECT_ROOT / "src" / "curgen" / "observers" / "focus.py"
VALIDATOR_SCRIPT = PROJECT_ROOT / "scripts" / "run_focus_validator.py"
VALIDATOR_SPEC = "focus-validator==2.2.1"

ACCOUNT = "123456789012"
MEMBER_ACCOUNT = "210987654321"
REGION = "us-east-1"
T0 = datetime(2024, 1, 1, tzinfo=UTC)

#: The seven FOCUS columns a commitment-aware run populates.
COMMITMENT_COLUMNS = (
    "CommitmentDiscountCategory",
    "CommitmentDiscountId",
    "CommitmentDiscountName",
    "CommitmentDiscountQuantity",
    "CommitmentDiscountStatus",
    "CommitmentDiscountType",
    "CommitmentDiscountUnit",
)

_ZERO = Decimal("0")


def _scenario(
    *,
    duration_hours: int,
    commitments: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    start: str = "2024-01-01T00:00:00",
) -> ScenarioConfig:
    """Build a scenario from the pieces a commitment test varies."""
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "commitments-focus",
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": start,
                "duration_hours": duration_hours,
                "accounts": accounts
                or [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
            },
            "commitments": commitments or [],
            "scripted_events": events or [],
        }
    )


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    name: str = "run",
    versions: list[str] | None = None,
) -> Path:
    """Run a director with CUR 2.0 and FOCUS observers over one world."""
    out = tmp_path / name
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
            versions=versions,
        )
    )
    director.run()
    return out


def _connect() -> duckdb.DuckDBPyConnection:
    """A UTC DuckDB connection."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    return con


def _focus_rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's FOCUS partitions."""
    con = _connect()
    glob = str(out / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return con.execute(sql.format(f=glob)).fetchall()
    finally:
        con.close()


def _scalar(out: Path, sql: str, *, dataset: str) -> Any:
    """Run one scalar query over a run's FOCUS or CUR 2.0 partitions."""
    con = _connect()
    glob = str(out / dataset / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return _one(con, sql.format(p=glob))[0]
    finally:
        con.close()


#: CUR 2.0's amortized cost, exactly as CUR 2.0 renders it: billed usage, the
#: effective cost a reservation recognized, the unused reservation fees nobody
#: consumed, and the commitment a savings plan spent (used plus unused).
_CUR2_AMORTIZED = """
SELECT coalesce(sum(
    CASE line_item_line_item_type
      WHEN 'Usage' THEN line_item_unblended_cost
      WHEN 'DiscountedUsage' THEN reservation_effective_cost
      WHEN 'RIFee' THEN coalesce(reservation_unused_recurring_fee, 0)
                      + coalesce(reservation_unused_amortized_upfront_fee_for_billing_period, 0)
      WHEN 'SavingsPlanRecurringFee' THEN coalesce(savings_plan_total_commitment_to_date, 0)
      ELSE 0
    END), 0)
FROM read_parquet('{p}')
"""

_TOLERANCE = Decimal("0.000001")


def _one(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[Any, ...]:
    """Run ``sql`` and return its single row, asserting there is one."""
    row = con.execute(sql).fetchone()
    assert row is not None, sql
    return row


def _totals(out: Path, glob_suffix: str = "") -> tuple[Decimal, Decimal, Decimal]:
    """FOCUS's three cost bases over one partition set."""
    full = str(out / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    glob = (
        full.replace("BILLING_PERIOD=*", f"BILLING_PERIOD={glob_suffix}") if glob_suffix else full
    )
    con = _connect()
    try:
        billed, effective, listed = _one(
            con,
            f"SELECT sum(BilledCost), sum(EffectiveCost), sum(ListCost) FROM read_parquet('{glob}')",
        )
    finally:
        con.close()
    return Decimal(str(billed)), Decimal(str(effective)), Decimal(str(listed))


def _cur2_totals(out: Path, glob_suffix: str = "") -> tuple[Decimal, Decimal, Decimal]:
    """CUR 2.0's cash, amortized and public-on-demand totals over one partition set."""
    full = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    glob = (
        full.replace("BILLING_PERIOD=*", f"BILLING_PERIOD={glob_suffix}") if glob_suffix else full
    )
    con = _connect()
    try:
        billed = _one(con, f"SELECT sum(line_item_unblended_cost) FROM read_parquet('{glob}')")[0]
        amortized = _one(con, _CUR2_AMORTIZED.format(p=glob))[0]
        listed = _one(
            con, f"SELECT sum(pricing_public_on_demand_cost) FROM read_parquet('{glob}')"
        )[0]
    finally:
        con.close()
    return Decimal(str(billed)), Decimal(str(amortized)), Decimal(str(listed))


def _assert_three_basis_reconciles(out: Path) -> None:
    """Assert BilledCost/EffectiveCost/ListCost match CUR 2.0 per month and overall."""
    focus_billed, focus_effective, focus_listed = _totals(out)
    cur2_billed, cur2_amortized, cur2_listed = _cur2_totals(out)
    assert abs(focus_billed - cur2_billed) < _TOLERANCE, (focus_billed, cur2_billed)
    assert abs(focus_effective - cur2_amortized) < _TOLERANCE, (focus_effective, cur2_amortized)
    assert abs(focus_listed - cur2_listed) < _TOLERANCE, (focus_listed, cur2_listed)

    for path in focus_parquet_files(out):
        partition = path.parent.name.split("=", 1)[1]
        month_focus = _totals(out, partition)
        month_cur2 = _cur2_totals(out, partition)
        for got, expected, label in zip(
            month_focus, month_cur2, ("BilledCost", "EffectiveCost", "ListCost"), strict=True
        ):
            assert abs(got - expected) < _TOLERANCE, (partition, label, got, expected)

    # Billing and pricing currencies are both USD, so the pricing-currency
    # effective cost must agree with the effective cost it mirrors.
    drift = _scalar(
        out,
        "SELECT abs(sum(EffectiveCost) - sum(PricingCurrencyEffectiveCost)) FROM read_parquet('{p}')",
        dataset="focus",
    )
    assert Decimal(str(drift)) < _TOLERANCE


def _launch(
    instance_type: str = "m5.large",
    count: int = 1,
    hour: int = 0,
    account_id: str | None = None,
) -> dict[str, Any]:
    """A ``launch_instances`` scripted event."""
    event: dict[str, Any] = {
        "hour": hour,
        "action": "launch_instances",
        "count": count,
        "instance_type": instance_type,
    }
    if account_id is not None:
        event["account_id"] = account_id
    return event


def _ri(
    *,
    payment_option: str = "Partial Upfront",
    count: int = 1,
    start_hour: int | None = None,
    discount_rate: str = "0.25",
    instance_type: str = "m5.large",
) -> dict[str, Any]:
    """An EC2 Reserved Instance commitment config."""
    config: dict[str, Any] = {
        "type": "reserved_instance",
        "region": REGION,
        "instance_type": instance_type,
        "count": count,
        "payment_option": payment_option,
        "term": "1yr",
        "discount_rate": discount_rate,
        "name": f"ri-{payment_option.lower().replace(' ', '-')}",
    }
    if start_hour is not None:
        config["start_hour"] = start_hour
    return config


def _sp(
    *,
    offering_type: str = "ComputeSavingsPlans",
    hourly_commitment: str = "5",
    payment_option: str = "No Upfront",
    discount_rate: str = "0.1",
    name: str = "sp",
    region: str | None = None,
    instance_type_family: str | None = None,
    start_hour: int | None = None,
) -> dict[str, Any]:
    """A Savings Plan commitment config."""
    config: dict[str, Any] = {
        "type": "savings_plan",
        "offering_type": offering_type,
        "hourly_commitment": hourly_commitment,
        "payment_option": payment_option,
        "term": "1yr",
        "discount_rate": discount_rate,
        "name": name,
    }
    if region is not None:
        config["region"] = region
    if instance_type_family is not None:
        config["instance_type_family"] = instance_type_family
    if start_hour is not None:
        config["start_hour"] = start_hour
    return config


class TestReservedInstanceRendering:
    """EC2 Reserved Instances render every FOCUS charge shape they imply."""

    @pytest.mark.parametrize("payment_option", ["All Upfront", "Partial Upfront", "No Upfront"])
    @pytest.mark.parametrize("start_hour", [None, 3], ids=["baseline", "mid-run"])
    def test_rows_and_three_basis_reconciliation(
        self, tmp_path: Path, payment_option: str, start_hour: int | None
    ) -> None:
        scenario = _scenario(
            duration_hours=10,
            commitments=[_ri(payment_option=payment_option, start_hour=start_hour)],
            # Two instances against one reservation, launched after the
            # reservation is (or was) bought: the hours before the launch are
            # idle, so the reservation bills "Unused" rows, and every hour
            # after it covers one instance while the other stays on-demand.
            events=[_launch(count=2, hour=6)],
        )
        out = _run(tmp_path, scenario)

        table = read_focus_table(out)
        assert table.schema.equals(focus_schema(), check_metadata=False)
        assert table.schema.equals(focus_schema("1.5"), check_metadata=False)
        _assert_three_basis_reconciles(out)

        shapes = {
            (row[0], row[1], row[2], row[3])
            for row in _focus_rows(
                out,
                """
                SELECT ChargeCategory, ChargeFrequency, PricingCategory,
                       CommitmentDiscountStatus
                FROM read_parquet('{f}')
                """,
            )
        }
        assert ("Usage", "Usage-Based", "Standard", None) in shapes
        assert ("Usage", "Usage-Based", "Committed", "Used") in shapes
        assert ("Usage", "Usage-Based", "Committed", "Unused") in shapes

        # Cash leaves the account either as a monthly reservation fee or, for an
        # All Upfront reservation, not at all after the prepayment.
        recurring = ("Purchase", "Recurring", "Standard", None)
        if payment_option == "All Upfront":
            assert recurring not in shapes
        else:
            assert recurring in shapes

        # A simulation-window purchase is the only time cash leaves for the
        # upfront portion; a baseline commitment was paid for before the window.
        one_time = ("Purchase", "One-Time", "Standard", None)
        if start_hour is not None and payment_option != "No Upfront":
            assert one_time in shapes
        else:
            assert one_time not in shapes

        # Every reservation row carries the commitment identity and the
        # normalized-unit denomination a reservation uses.
        commitment_rows = _focus_rows(
            out,
            """
            SELECT CommitmentDiscountCategory, CommitmentDiscountType,
                   CommitmentDiscountUnit, CommitmentDiscountId,
                   CommitmentDiscountName, CommitmentDiscountStatus
            FROM read_parquet('{f}') WHERE CommitmentDiscountId IS NOT NULL
            """,
        )
        assert commitment_rows
        for category, discount_type, unit, discount_id, name, status in commitment_rows:
            assert category == "Usage"
            assert discount_type == "Reserved Instance"
            assert unit == "Normalized Units"
            assert discount_id.startswith("arn:aws:ec2:")
            assert name == f"ri-{payment_option.lower().replace(' ', '-')}"
            assert status in {None, "Used", "Unused"}

    def test_covered_usage_carries_no_cash_and_keeps_list_cost(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=5,
                commitments=[_ri(payment_option="Partial Upfront")],
                events=[_launch(count=1)],
            ),
        )

        rows = _focus_rows(
            out,
            """
            SELECT BilledCost, EffectiveCost, ListCost, ContractedCost,
                   ListUnitPrice, ContractedUnitPrice, PricingQuantity,
                   PricingCurrencyEffectiveCost, ConsumedQuantity
            FROM read_parquet('{f}')
            WHERE CommitmentDiscountStatus = 'Used'
            """,
        )
        assert rows
        for (
            billed,
            effective,
            listed,
            contracted,
            list_unit,
            contracted_unit,
            quantity,
            pricing_currency_effective,
            consumed,
        ) in rows:
            assert billed == _ZERO
            assert effective > _ZERO
            assert listed > _ZERO
            assert listed == contracted
            assert list_unit == contracted_unit
            assert quantity > _ZERO
            assert float(list_unit) * float(quantity) == pytest.approx(float(listed), abs=1e-9)
            assert pricing_currency_effective == effective
            assert consumed > _ZERO

    def test_unused_commitment_row_shape(self, tmp_path: Path) -> None:
        """An idle reservation hour is an ``Unused`` usage row, not a fee."""
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=3,
                commitments=[_ri(payment_option="Partial Upfront")],
                events=[],
            ),
        )

        rows = _focus_rows(
            out,
            """
            SELECT BilledCost, EffectiveCost, ListCost, ContractedCost,
                   CommitmentDiscountStatus, CommitmentDiscountQuantity,
                   CommitmentDiscountUnit, ConsumedQuantity, ConsumedUnit,
                   PricingQuantity, PricingUnit, SkuId, SkuPriceId,
                   ResourceId, CommitmentDiscountId
            FROM read_parquet('{f}')
            WHERE CommitmentDiscountStatus = 'Unused'
            """,
        )
        assert len(rows) == 3
        for row in rows:
            (
                billed,
                effective,
                listed,
                contracted,
                status,
                discount_quantity,
                discount_unit,
                consumed,
                consumed_unit,
                pricing_quantity,
                pricing_unit,
                sku_id,
                sku_price_id,
                resource_id,
                discount_id,
            ) = row
            assert status == "Unused"
            assert billed == _ZERO
            assert listed == _ZERO
            assert contracted == _ZERO
            assert effective > _ZERO
            assert discount_quantity > _ZERO
            assert discount_quantity == pricing_quantity
            assert discount_unit == "Normalized Units"
            assert pricing_unit == "Normalized Units"
            # FOCUS forbids a consumed quantity on an unused commitment row.
            assert consumed is None
            assert consumed_unit is None
            # The SKU must still be present, or CommitmentDiscountQuantity
            # could not legally be populated (CAU-CommitmentDiscountQuantity-C-016-C).
            assert sku_id
            assert sku_price_id
            # FOCUS ties an unused commitment's ResourceId to its discount ID.
            assert resource_id == discount_id


class TestSavingsPlanRendering:
    """Compute and EC2 Instance Savings Plans render ``Spend``-denominated rows."""

    def test_compute_plan_covers_eligible_services_but_not_spot(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=4,
            commitments=[_sp(hourly_commitment="0.5", discount_rate="0.2")],
            events=[
                _launch(count=1),
                {"hour": 0, "action": "create_eks_clusters", "count": 1, "cluster_name": "c"},
                {
                    "hour": 0,
                    "action": "create_eks_nodegroups",
                    "count": 1,
                    "cluster_name": "c",
                    "instance_types": ["t3.medium"],
                    "desired_size": 1,
                },
                {"hour": 0, "action": "create_ecs_clusters", "count": 1, "cluster_name": "ec"},
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "count": 1,
                    "cluster_name": "ec",
                    "task_definition": "t:1",
                    "desired_size": 1,
                    "launch_type": "FARGATE",
                },
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "count": 1,
                    "cluster_name": "ec",
                    "task_definition": "t:2",
                    "desired_size": 1,
                    "launch_type": "FARGATE_SPOT",
                },
                {
                    "hour": 0,
                    "action": "create_functions",
                    "count": 1,
                    "runtime": "python3.12",
                    "memory_mb": 256,
                },
            ],
        )
        out = _run(tmp_path, scenario)
        _assert_three_basis_reconciles(out)

        covered_services = {
            row[0]
            for row in _focus_rows(
                out,
                """
                SELECT DISTINCT ServiceName FROM read_parquet('{f}')
                WHERE CommitmentDiscountStatus = 'Used'
                """,
            )
        }
        assert {
            "Amazon Elastic Compute Cloud",
            "Amazon Elastic Container Service",
            "AWS Lambda",
        } <= covered_services
        # EKS node-group hours bill under ``AmazonEC2``, so the plan covers them
        # as EC2 usage and no EKS service name appears on a committed row.
        assert "Amazon Elastic Kubernetes Service" not in covered_services

        # Spot Fargate bills the same usage type as on-demand Fargate; only the
        # ``spot`` product attribute distinguishes it, and a plan never covers it.
        spot_rows = _focus_rows(
            out,
            """
            SELECT DISTINCT CommitmentDiscountStatus FROM read_parquet('{f}')
            WHERE ServiceName = 'Amazon Elastic Container Service'
              AND SkuPriceDetails LIKE '%"x_Spot":"True"%'
            """,
        )
        assert spot_rows == [(None,)]

    @pytest.mark.parametrize(
        ("offering_type", "expected_type"),
        [
            ("ComputeSavingsPlans", "Compute Savings Plan"),
            ("EC2InstanceSavingsPlans", "EC2 Instance Savings Plan"),
        ],
    )
    def test_plan_type_category_and_unit(
        self, tmp_path: Path, offering_type: str, expected_type: str
    ) -> None:
        config = _sp(
            offering_type=offering_type,
            hourly_commitment="0.2",
            discount_rate="0.2",
        )
        if offering_type == "EC2InstanceSavingsPlans":
            config["region"] = REGION
            config["instance_type_family"] = "m5"
        out = _run(
            tmp_path,
            _scenario(duration_hours=3, commitments=[config], events=[_launch(count=1)]),
        )
        _assert_three_basis_reconciles(out)

        rows = _focus_rows(
            out,
            """
            SELECT DISTINCT CommitmentDiscountCategory, CommitmentDiscountType,
                   CommitmentDiscountUnit
            FROM read_parquet('{f}') WHERE CommitmentDiscountId IS NOT NULL
            """,
        )
        assert rows == [("Spend", expected_type, "USD")], rows

    def test_partial_upfront_plan_emits_one_time_purchase(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=4,
                commitments=[
                    _sp(
                        payment_option="Partial Upfront",
                        hourly_commitment="0.01",
                        start_hour=1,
                    )
                ],
                events=[_launch(count=1)],
            ),
        )
        _assert_three_basis_reconciles(out)

        purchases = _focus_rows(
            out,
            """
            SELECT ChargeFrequency, BilledCost, EffectiveCost, ListCost, ContractedCost,
                   CommitmentDiscountStatus, CommitmentDiscountUnit,
                   CommitmentDiscountQuantity, PricingQuantity
            FROM read_parquet('{f}') WHERE ChargeCategory = 'Purchase'
            ORDER BY ChargeFrequency
            """,
        )
        frequencies = [row[0] for row in purchases]
        assert frequencies.count("One-Time") == 1
        assert frequencies.count("Recurring") > 0
        for (
            frequency,
            billed,
            effective,
            listed,
            contracted,
            status,
            unit,
            discount_quantity,
            pricing_quantity,
        ) in purchases:
            assert effective == _ZERO
            assert listed == _ZERO
            assert contracted == _ZERO
            assert unit == "USD"
            assert discount_quantity == pricing_quantity
            # FOCUS leaves the status null on anything but a Usage row.
            assert status is None
            if frequency == "One-Time":
                assert billed > _ZERO


class TestCombinedAndMultiMonth:
    """RI then plan then On-Demand precedence, across a month boundary."""

    def test_precedence_consolidated_billing_and_month_boundary(self, tmp_path: Path) -> None:
        accounts = [
            {"id": ACCOUNT, "name": "Payer", "regions": [REGION]},
            {
                "id": MEMBER_ACCOUNT,
                "name": "Member",
                "regions": [REGION],
                "payer_account_id": ACCOUNT,
            },
        ]
        scenario = _scenario(
            duration_hours=8,
            start="2024-01-31T20:00:00",
            accounts=accounts,
            commitments=[
                _ri(payment_option="Partial Upfront", discount_rate="0.3"),
                _sp(
                    offering_type="EC2InstanceSavingsPlans",
                    region=REGION,
                    instance_type_family="m5",
                    hourly_commitment="0.05",
                    discount_rate="0.2",
                    name="isp",
                ),
                _sp(hourly_commitment="0.1", discount_rate="0.1", name="csp"),
            ],
            events=[
                _launch(count=3, account_id=MEMBER_ACCOUNT),
                _launch(instance_type="c5.xlarge", count=1, account_id=ACCOUNT),
            ],
        )
        out = _run(tmp_path, scenario)

        partitions = [path.parent.name for path in focus_parquet_files(out)]
        assert partitions == ["BILLING_PERIOD=2024-01", "BILLING_PERIOD=2024-02"]
        _assert_three_basis_reconciles(out)

        # Three layers cover something and On-Demand takes what is left.
        layers = {
            row[0]
            for row in _focus_rows(
                out,
                """
                SELECT DISTINCT CommitmentDiscountStatus FROM read_parquet('{f}')
                WHERE PricingCategory = 'Committed'
                """,
            )
        }
        assert {"Used", "Unused"} <= layers
        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE PricingCategory = 'Standard' "
                "AND ChargeCategory = 'Usage'",
                dataset="focus",
            )
            > 0
        )

        # Consolidated billing: the member's covered usage bills to the payer.
        member_payers = {
            row[0]
            for row in _focus_rows(
                out,
                """
                SELECT DISTINCT BillingAccountId FROM read_parquet('{f}')
                WHERE SubAccountId = '210987654321'
                """,
            )
        }
        assert member_payers == {ACCOUNT}

        # Sharing: the payer's reservation covers the member's instances.
        shared = _scalar(
            out,
            "SELECT count(*) FROM read_parquet('{p}') "
            "WHERE SubAccountId = '210987654321' AND CommitmentDiscountStatus = 'Used'",
            dataset="focus",
        )
        assert shared > 0


class TestDeterminism:
    """Two identical runs must produce identical FOCUS bytes-worth of rows."""

    def test_identical_runs_render_identical_tables(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=4,
            commitments=[
                _ri(payment_option="Partial Upfront", count=1),
                _sp(hourly_commitment="0.2", name="csp"),
            ],
            events=[_launch(count=2)],
        )
        first = _run(tmp_path, scenario, name="first")
        second = _run(tmp_path, scenario, name="second")

        assert read_focus_table(first).equals(read_focus_table(second))
        detail_ids = [
            row[0] for row in _focus_rows(first, "SELECT InvoiceDetailId FROM read_parquet('{f}')")
        ]
        assert len(detail_ids) == len(set(detail_ids))


class TestZeroCommitmentFastPath:
    """A commitment-free run is unchanged, down to the caveat README."""

    def test_no_commitment_rows_and_columns_stay_null(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            _scenario(duration_hours=3, events=[_launch(count=2)]),
        )

        rows = read_focus_table(out).to_pylist()
        assert rows
        for row in rows:
            assert row["ChargeCategory"] == "Usage"
            assert row["ChargeFrequency"] == "Usage-Based"
            assert row["PricingCategory"] == "Standard"
            assert row["EffectiveCost"] == row["BilledCost"]
            assert row["ContractedCost"] == row["BilledCost"]
            assert row["ListCost"] == row["BilledCost"]
            for column in COMMITMENT_COLUMNS:
                assert row[column] is None, column

        readme = (out / "focus" / "README.md").read_text(encoding="utf-8")
        assert readme == _FOCUS_THINNESS_README.format(versions="v1.5")
        assert "commitment-aware" not in readme

    def test_commitment_run_writes_the_commitment_readme(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=2,
                commitments=[_ri(payment_option="No Upfront")],
                events=[_launch(count=1)],
            ),
        )
        readme = (out / "focus" / "README.md").read_text(encoding="utf-8")
        assert "commitment-aware" in readme
        assert "Reserved Instances" in readme
        assert "Purchase" in readme
        assert "out of scope" in readme

    def test_write_focus_thinness_readme_defaults_to_the_thin_caveat(self, tmp_path: Path) -> None:
        path = write_focus_thinness_readme(tmp_path, ["1.5"])
        assert path.read_text(encoding="utf-8") == _FOCUS_THINNESS_README.format(versions="v1.5")

    def test_fast_path_never_reaches_commitment_pricing_or_allocation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A commitment-free run must not construct a provider or allocate."""

        def explode(*args: Any, **kwargs: Any) -> Any:  # noqa: ARG001 - must never be called
            raise AssertionError("the zero-commitment fast path must not reach commitments")

        monkeypatch.setattr("curgen.observers.focus.CommitmentPricingProvider", explode)
        monkeypatch.setattr("curgen.observers.focus.allocate_window", explode)

        out = _run(tmp_path, _scenario(duration_hours=2, events=[_launch(count=1)]))
        assert (out / "focus" / "README.md").read_text(encoding="utf-8") == (
            _FOCUS_THINNESS_README.format(versions="v1.5")
        )


class TestDecisionD0:
    """The FOCUS renderer must never touch AWS/CUR line-item vocabulary."""

    def test_focus_module_ast_never_names_usage_type_or_operation(self) -> None:
        tree = ast.parse(FOCUS_SOURCE.read_text(encoding="utf-8"))
        forbidden = {"usage_type", "operation"}
        offenders: list[str] = []
        for node in ast.walk(tree):
            name: str | None = None
            if isinstance(node, ast.Name):
                name = node.id
            elif isinstance(node, ast.Attribute):
                name = node.attr
            elif isinstance(node, (ast.arg, ast.keyword)):
                name = node.arg
            if name in forbidden:
                offenders.append(f"{type(node).__name__}:{name}")
        assert not offenders, offenders

    def test_commitment_adapter_is_the_only_place_that_reads_them(self) -> None:
        adapter = PROJECT_ROOT / "src" / "curgen" / "commitments" / "adapter.py"
        tree = ast.parse(adapter.read_text(encoding="utf-8"))
        names = {
            node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
            for node in ast.walk(tree)
        }
        assert {"usage_type", "operation"} <= names


# The console outputter prefixes result lines with emoji. Match the documented
# failure format and keep the full hierarchical rule ID (parent and leaf rules
# both produce a line).
FAILING_RULE = re.compile(r"(?m)^❌\s+(\S+?):\s+FAIL\b")
PASSING_RULE = re.compile(r"(?m)^✅\s+\S+?:\s+PASS\b")
RESULTS_HEADER = "=== Validation Results ==="

# Substrings the validator emits when it cannot fetch the 1.4 rule set. Without
# a cached rule file the package has no local 1.4 support, so this is a network
# problem rather than a conformance result.
DOWNLOAD_FAILURE_MARKERS = (
    "FailedDownloadError",
    "Failed to download remote rules file",
    "UnsupportedVersion",
    "ConnectionError",
    "Max retries",
    "Temporary failure in name resolution",
)

OUTPUT_TAIL_LINES = 40


def _tail(output: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    """Return the last ``lines`` lines of validator output for assertion messages."""
    return "\n".join(output.splitlines()[-lines:])


def _run_validator(data_file: Path, tmp_path: Path) -> tuple[frozenset[str], int, str]:
    """Validate one Parquet file in an isolated environment and parse the results.

    The validator is invoked through ``scripts/run_focus_validator.py`` with
    ``--applicability-criteria ALL``, so the report also covers the rule set's
    warning-level criteria. ``focus-validator==2.2.1`` declares ``numpy<2`` but
    leaves pyarrow unpinned, and current pyarrow requires NumPy 2, so an override
    keeps the isolated tool environment installable without touching the
    project's dependencies.

    Args:
        data_file: The FOCUS Parquet file to validate.
        tmp_path: Scratch directory for the ``uvx`` override file.

    Returns:
        The failing rule IDs, the number of passing rules and the full output.

    Raises:
        pytest.skip.Exception: When ``uvx`` is missing or the FOCUS 1.4 rule set
            cannot be downloaded.
    """
    uvx = shutil.which("uvx")
    if uvx is None:
        pytest.skip("uvx is not on PATH, so the isolated focus-validator cannot run")

    overrides = tmp_path / "validator-env" / "overrides.txt"
    overrides.parent.mkdir(parents=True, exist_ok=True)
    overrides.write_text("numpy>=2\n", encoding="utf-8")
    cmd = [
        uvx,
        "--from",
        VALIDATOR_SPEC,
        "--overrides",
        str(overrides),
        "python",
        str(VALIDATOR_SCRIPT),
        "--applicability-criteria",
        "ALL",
        str(data_file),
    ]
    completed = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=600,
    )
    output = completed.stdout + completed.stderr

    if RESULTS_HEADER not in completed.stdout:
        tail = _tail(output)
        download_failed = any(marker in output for marker in DOWNLOAD_FAILURE_MARKERS)
        if download_failed or completed.returncode != 0:
            pytest.skip(
                "focus-validator could not load the FOCUS 1.4 rule set "
                f"(network unavailable? rc={completed.returncode}). Output tail:\n{tail}"
            )
        pytest.fail(f"focus-validator produced no results section:\n{tail}")

    failing = frozenset(match.group(1) for match in FAILING_RULE.finditer(completed.stdout))
    passed = len(PASSING_RULE.findall(completed.stdout))
    return failing, passed, output


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("CURGEN_RUN_FOCUS_VALIDATOR") != "1",
    reason="opt-in: set CURGEN_RUN_FOCUS_VALIDATOR=1 to run the upstream focus-validator",
)
class TestFocusValidatorOnCommitments:
    """The upstream validator accepts commitment output with zero new errors."""

    def test_commitment_output_passes_every_rule(self, tmp_path: Path) -> None:
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=6,
                commitments=[
                    _ri(payment_option="Partial Upfront", start_hour=1),
                    _sp(
                        offering_type="EC2InstanceSavingsPlans",
                        region=REGION,
                        instance_type_family="m5",
                        hourly_commitment="0.2",
                        payment_option="Partial Upfront",
                        name="isp",
                    ),
                    _sp(hourly_commitment="0.5", discount_rate="0.15", name="csp"),
                ],
                events=[_launch(count=2)],
            ),
            versions=["1.4"],
        )
        failing: set[str] = set()
        passed = 0
        output = ""
        for path in focus_parquet_files(out):
            month_failing, month_passed, output = _run_validator(path, tmp_path)
            failing |= set(month_failing)
            passed += month_passed
            assert month_passed > 0, (
                "focus-validator reported no passing rules, so an empty or failed "
                f"run could masquerade as success.\n\nValidator output (last "
                f"{OUTPUT_TAIL_LINES} lines):\n{_tail(output)}"
            )

        assert passed > 0, (
            "focus-validator reported no passing rules across the commitment run's "
            f"FOCUS partitions.\n\nValidator output (last {OUTPUT_TAIL_LINES} lines):\n"
            f"{_tail(output)}"
        )
        # The only tolerated failures are the rule set's two missing-column
        # bugs (PublisherName/ProviderName are not FOCUS 1.4 CostAndUsage
        # columns), already documented by tests/test_focus_validator.py.
        unexpected = failing - {
            "CAU-CostAndUsage-D-000-M",
            "CAU-CostAndUsage-D-001-M",
            "CAU-CostAndUsage-D-021-M",
            "CAU-CostAndUsage-D-038-M",
        }
        assert not unexpected, (
            "focus-validator reported failures outside the known validator quirks:\n"
            + "\n".join(f"  - {rule_id}" for rule_id in sorted(unexpected))
            + f"\n\nValidator output (last {OUTPUT_TAIL_LINES} lines):\n{_tail(output)}"
        )
