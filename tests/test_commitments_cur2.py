"""CUR 2.0 commitment rendering (WP-08).

The commitment engine (``curgen.commitments``) allocates hourly usage through
Reserved Instances, then Savings Plans, then public On-Demand. This module
verifies the renderer that turns that allocation into CUR 2.0 Parquet: the
50 newly in-scope commitment columns, the cash/amortized conservation
identities AWS itself publishes, and the row shapes real FinOps queries read.

Every end-to-end test runs a real :class:`~curgen.director.FluxDirector` with a
real :class:`~curgen.observers.cur2.CUR2Observer` and queries the written
Parquet with DuckDB, so the assertions are the ones a consumer would run --
not re-derivations of the allocator's own bookkeeping. Synthetic scenarios use
``discount_rate`` overrides so the tests do not depend on the published
commitment pricing artifact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pytest

from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.commitments.models import (
    CommitmentLedger,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.schemas import cur2_schema
from curgen.world import WorldState

ACCOUNT = "123456789012"
MEMBER_ACCOUNT = "210987654321"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _scenario(
    *,
    duration_hours: int,
    commitments: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    start: str = START,
) -> ScenarioConfig:
    """Build a scenario from the pieces a commitment test varies."""
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "commitments-cur2",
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


def _run(tmp_path: Path, scenario: ScenarioConfig, name: str = "run") -> Path:
    """Run a director with a CUR 2.0 observer and return the output directory."""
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
    director.run()
    return out


def _connect(out: Path) -> tuple[duckdb.DuckDBPyConnection, str]:
    """A UTC DuckDB connection over every partition of a run's CUR 2.0 output."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "curgen-cur2-00001.zstd.parquet")
    return con, glob


def _scalar(out: Path, sql: str) -> Any:
    """Run one scalar query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        return con.execute(sql.format(p=glob)).fetchone()[0]  # type: ignore[union-attr]
    finally:
        con.close()


def _rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        return con.execute(sql.format(p=glob)).fetchall()
    finally:
        con.close()


def _launch(instance_type: str = "m5.large", count: int = 1, hour: int = 0) -> dict[str, Any]:
    return {
        "hour": hour,
        "action": "launch_instances",
        "count": count,
        "instance_type": instance_type,
    }


def _ri(
    *,
    payment_option: str = "Partial Upfront",
    count: int = 1,
    start_hour: int | None = None,
    discount_rate: str = "0.25",
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "type": "reserved_instance",
        "region": REGION,
        "instance_type": "m5.large",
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


#: The cash/amortized conservation identity AWS publishes for Reserved Instances.
_RI_CONSERVATION = """
SELECT
  abs(
    sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
             THEN reservation_effective_cost ELSE 0 END)
  + sum(CASE WHEN line_item_line_item_type = 'RIFee'
             THEN reservation_unused_recurring_fee
                  + reservation_unused_amortized_upfront_fee_for_billing_period
             ELSE 0 END)
  - sum(CASE WHEN line_item_line_item_type = 'RIFee'
             THEN line_item_unblended_cost
                  + reservation_amortized_upfront_fee_for_billing_period
             ELSE 0 END)
  ) AS residual
FROM read_parquet('{p}')
"""


class TestRIEndToEnd:
    """EC2 Reserved Instances render ``DiscountedUsage``, ``Fee`` and ``RIFee``."""

    @pytest.mark.parametrize("payment_option", ["All Upfront", "Partial Upfront", "No Upfront"])
    @pytest.mark.parametrize("start_hour", [None, 3], ids=["baseline", "mid-run"])
    def test_rows_schema_and_conservation(
        self, tmp_path: Path, payment_option: str, start_hour: int | None
    ) -> None:
        scenario = _scenario(
            duration_hours=8,
            commitments=[_ri(payment_option=payment_option, start_hour=start_hour)],
            events=[_launch(count=2)],
        )
        out = _run(tmp_path, scenario)

        table = read_cur2_table(out)
        assert table.schema.equals(cur2_schema(), check_metadata=False)
        # Values that the pinned schema types as strings must round-trip as
        # strings even though they hold numbers.
        schema = table.schema
        assert pa.types.is_string(schema.field("reservation_number_of_reservations").type)
        assert pa.types.is_string(schema.field("reservation_start_time").type)
        assert pa.types.is_floating(schema.field("reservation_effective_cost").type)
        assert pa.types.is_floating(schema.field("line_item_normalization_factor").type)

        row_types = {
            row[0]
            for row in _rows(
                out, "SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')"
            )
        }
        assert "DiscountedUsage" in row_types
        assert "RIFee" in row_types
        expected_fee = start_hour is not None and payment_option != "No Upfront"
        assert ("Fee" in row_types) is expected_fee
        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type = 'RIFee'",
            )
            == 1
        )

        residual = _scalar(out, _RI_CONSERVATION)
        assert residual < 1e-6

        # Utilization is reserved capacity consumed: one full reservation-hour
        # per ``DiscountedUsage`` row (the RI covers exactly one of the two
        # instances), over every hour the RI was tallied, including idle ones.
        covered_hours = _scalar(
            out,
            "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type = 'DiscountedUsage'",
        )
        reserved_hours = _scalar(
            out,
            """
            SELECT sum(CAST(reservation_total_reserved_units AS DOUBLE))
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'RIFee'
            """,
        )
        utilization = _scalar(
            out,
            """
            SELECT (sum(CAST(reservation_total_reserved_normalized_units AS DOUBLE))
                    - sum(CAST(reservation_unused_normalized_unit_quantity AS DOUBLE)))
                   / sum(CAST(reservation_total_reserved_normalized_units AS DOUBLE)) * 100
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'RIFee'
            """,
        )
        assert utilization == pytest.approx(covered_hours / reserved_hours * 100, abs=1e-9)
        # Coverage is the on-demand cost the RIs covered, purely from usage rows.
        coverage = _scalar(
            out,
            """
            SELECT sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
                            THEN pricing_public_on_demand_cost ELSE 0 END)
                   / sum(CASE WHEN line_item_line_item_type IN ('Usage', 'DiscountedUsage')
                              THEN pricing_public_on_demand_cost ELSE 0 END) * 100
            FROM read_parquet('{p}')
            """,
        )
        if start_hour is None:
            # Every billed hour had the RI active, covering one of two
            # identical instances.
            assert coverage == pytest.approx(50.0, abs=1e-9)
        else:
            # The first hours ran before the purchase, so coverage is lower.
            assert 0.0 < coverage < 50.0

    def test_discounted_usage_carries_amortized_cost_and_no_cash(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=5,
            commitments=[_ri(payment_option="Partial Upfront")],
            events=[_launch(count=1)],
        )
        out = _run(tmp_path, scenario)

        rows = _rows(
            out,
            """
            SELECT line_item_unblended_cost, reservation_effective_cost,
                   reservation_amortized_upfront_cost_for_usage,
                   reservation_recurring_fee_for_usage,
                   line_item_normalization_factor,
                   line_item_normalized_usage_amount,
                   reservation_reservation_a_r_n, reservation_subscription_id,
                   pricing_term, pricing_purchase_option,
                   pricing_lease_contract_length, pricing_offering_class,
                   line_item_line_item_description
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'DiscountedUsage'
            """,
        )
        assert rows
        for (
            cash,
            effective,
            amortized_upfront,
            recurring,
            normalization,
            normalized_usage,
            arn,
            subscription_id,
            pricing_term,
            purchase_option,
            lease_length,
            offering_class,
            description,
        ) in rows:
            assert cash == 0.0
            assert effective > 0.0
            assert effective == pytest.approx(amortized_upfront + recurring, abs=1e-12)
            # m5.large's AWS normalization factor is 4.
            assert normalization == 4.0
            assert normalized_usage == pytest.approx(4.0)
            assert arn.startswith("arn:aws:ec2:")
            assert subscription_id is not None and subscription_id.isdigit()
            assert pricing_term == "Reserved"
            assert purchase_option == "Partial Upfront"
            assert lease_length == "1yr"
            assert offering_class == "standard"
            assert description


class TestSavingsPlanEndToEnd:
    """Compute and EC2 Instance Savings Plans render CUR's covered/negation pairs."""

    def test_compute_plan_covers_ec2_eks_ecs_and_lambda(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=4,
            commitments=[
                _sp(
                    offering_type="EC2InstanceSavingsPlans",
                    region=REGION,
                    instance_type_family="m5",
                    hourly_commitment="0.2",
                    name="isp",
                ),
                _sp(hourly_commitment="5", name="csp"),
            ],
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
                    "action": "create_functions",
                    "count": 1,
                    "runtime": "python3.12",
                    "memory_mb": 256,
                },
            ],
        )
        out = _run(tmp_path, scenario)

        # Covered and negation costs cancel exactly: plans never change the
        # unblended cost CUR reports for covered usage.
        covered_cash = _scalar(
            out,
            """
            SELECT abs(sum(line_item_unblended_cost)) FROM read_parquet('{p}')
            WHERE line_item_line_item_type IN ('SavingsPlanCoveredUsage', 'SavingsPlanNegation')
            """,
        )
        assert covered_cash < 1e-9

        # Every dollar the plans spent is exactly the effective cost of the
        # usage they covered.
        spent_vs_effective = _scalar(
            out,
            """
            SELECT abs(
              (SELECT sum(savings_plan_savings_plan_effective_cost)
               FROM read_parquet('{p}')
               WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage')
              - (SELECT sum(savings_plan_used_commitment)
                 FROM read_parquet('{p}')
                 WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'))
            """,
        )
        assert spent_vs_effective < 1e-6

        # The per-hour commitment split conserves the plan's commitment.
        split_residual = _scalar(
            out,
            """
            SELECT abs(sum(savings_plan_amortized_upfront_commitment_for_billing_period
                           + savings_plan_recurring_commitment_for_billing_period)
                       - sum(savings_plan_total_commitment_to_date))
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'
            """,
        )
        assert split_residual < 1e-9

        covered_products = {
            row[0]
            for row in _rows(
                out,
                """
                SELECT DISTINCT line_item_product_code FROM read_parquet('{p}')
                WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage'
                """,
            )
        }
        assert {"AmazonEC2", "AmazonECS", "AWSLambda"} <= covered_products

        # EC2 Instance plan precedence: the m5 hours are covered by a single
        # plan, and that plan is not the one covering the EKS node-group hours.
        m5_arns = {
            row[0]
            for row in _rows(
                out,
                """
                SELECT DISTINCT savings_plan_savings_plan_a_r_n FROM read_parquet('{p}')
                WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage'
                  AND line_item_usage_type = 'BoxUsage:m5.large'
                """,
            )
        }
        node_arns = {
            row[0]
            for row in _rows(
                out,
                """
                SELECT DISTINCT savings_plan_savings_plan_a_r_n FROM read_parquet('{p}')
                WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage'
                  AND line_item_usage_type = 'BoxUsage:t3.medium'
                """,
            )
        }
        assert len(m5_arns) == 1
        assert node_arns
        assert m5_arns.isdisjoint(node_arns)

        # Cash equals amortized when nothing was prepaid: covered+negation
        # cancel, the recurring fee is the commitment, and unused commitment is
        # spread across the same hours.
        cash = _scalar(out, "SELECT sum(line_item_unblended_cost) FROM read_parquet('{p}')")
        amortized = _scalar(
            out,
            """
            SELECT sum(CASE line_item_line_item_type
                         WHEN 'SavingsPlanCoveredUsage' THEN savings_plan_savings_plan_effective_cost
                         WHEN 'Usage' THEN line_item_unblended_cost
                         WHEN 'SavingsPlanRecurringFee'
                              THEN savings_plan_total_commitment_to_date
                                - savings_plan_used_commitment
                         ELSE 0 END)
            FROM read_parquet('{p}')
            """,
        )
        assert cash == pytest.approx(amortized, abs=1e-6)

    def test_partial_upfront_plan_splits_commitment_and_emits_upfront_fee(
        self, tmp_path: Path
    ) -> None:
        scenario = _scenario(
            duration_hours=4,
            commitments=[
                _sp(payment_option="Partial Upfront", hourly_commitment="0.01", start_hour=1)
            ],
            events=[_launch(count=1)],
        )
        out = _run(tmp_path, scenario)

        fee_rows = _rows(
            out,
            """
            SELECT line_item_line_item_type, line_item_unblended_cost, line_item_usage_amount,
                   pricing_unit, savings_plan_payment_option, savings_plan_savings_plan_a_r_n,
                   savings_plan_total_commitment_to_date, savings_plan_used_commitment,
                   savings_plan_amortized_upfront_commitment_for_billing_period,
                   savings_plan_recurring_commitment_for_billing_period,
                   line_item_line_item_description
            FROM read_parquet('{p}')
            WHERE line_item_line_item_type LIKE 'SavingsPlan%Fee'
            """,
        )
        upfront = [row for row in fee_rows if row[0] == "SavingsPlanUpfrontFee"]
        recurring = [row for row in fee_rows if row[0] == "SavingsPlanRecurringFee"]
        # A mid-run, non-No-Upfront purchase emits exactly one one-time fee.
        assert len(upfront) == 1
        _, cost, usage_amount, unit, payment, arn, _, _, _, _, desc = upfront[0]
        assert payment == "Partial Upfront"
        assert unit == "Quantity"
        assert usage_amount == pytest.approx(1.0)
        assert cost > 0.0
        assert arn.startswith("arn:aws:savingsplans:")
        assert desc
        assert recurring
        for row in recurring:
            (
                _,
                cost,
                usage_amount,
                unit,
                payment,
                arn,
                total,
                used,
                amortized,
                recurring_fee,
                desc,
            ) = row
            assert payment == "Partial Upfront"
            assert unit == "Hrs"
            assert cost == pytest.approx(recurring_fee)
            assert usage_amount == pytest.approx(total)
            assert amortized + recurring_fee == pytest.approx(total)
            assert 0.0 <= used <= total + 1e-12
            assert arn.startswith("arn:aws:savingsplans:")
            assert desc

    def test_fargate_spot_is_never_covered_by_a_compute_plan(self, tmp_path: Path) -> None:
        """Spot-hour Fargate bills the same usage type as on-demand Fargate.

        The only reliable discriminator is ``product_attributes["spot"]``,
        which the renderer propagates to the allocator. A Compute Savings Plan
        must leave those rows as ``Usage``.
        """
        scenario = _scenario(
            duration_hours=2,
            commitments=[_sp(hourly_commitment="1", discount_rate="0.2")],
        )
        interval_ledger = IntervalLedger()
        interval_ledger._closed_intervals.append(  # noqa: SLF001 - inject a synthetic spot interval
            BillingInterval(
                resource_id="ecs-fargate-spot",
                resource_type="ecs_service",
                account_id=ACCOUNT,
                region=REGION,
                start_time=T0,
                end_time=T0 + timedelta(hours=2),
                key=("running", "active", ACCOUNT, REGION, "FARGATE_SPOT", 1, "256", "512"),
                is_billable=True,
            )
        )
        commitment_ledger = CommitmentLedger()
        commitment_ledger.add(
            SavingsPlanCommitment(
                commitment_id="sp-compute",
                arn="arn:aws:savingsplans::123456789012:savingsplan/compute",
                owner_account_id=ACCOUNT,
                offering_type=SavingsPlanOfferingType.COMPUTE,
                hourly_commitment=Decimal("1"),
                discount_rate=Decimal("0.2"),
                start_time=T0 - timedelta(days=30),
                end_time=T0 + timedelta(days=300),
            )
        )
        out = tmp_path / "spot"
        CUR2Observer(
            out,
            WorldState(seed=1),
            PricingLoader(),
            interval_ledger,
            scenario,
            commitment_ledger=commitment_ledger,
        ).finalize()

        fargate_rows = _rows(
            out,
            """
            SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')
            WHERE line_item_product_code = 'AmazonECS'
            """,
        )
        assert fargate_rows == [("Usage",)]
        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage'",
            )
            == 0
        )
        used = _scalar(
            out,
            """
            SELECT sum(savings_plan_used_commitment) FROM read_parquet('{p}')
            WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'
            """,
        )
        assert used == 0.0

        spot_rate = (
            PricingLoader()
            .price_ecs_fargate(cpu="256", memory="512", region=REGION, spot=True)[0]
            .rate
        )
        rendered_rates = {
            row[0]
            for row in _rows(
                out,
                """
                SELECT DISTINCT line_item_unblended_rate FROM read_parquet('{p}')
                WHERE line_item_usage_type LIKE 'Fargate-vCPU%'
                """,
            )
        }
        assert float(spot_rate) == pytest.approx(float(next(iter(rendered_rates))))


class TestMultiMonthRI:
    """A run crossing a month boundary partitions ``RIFee`` per month."""

    def test_rif_fee_split_per_calendar_month(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=8,
            start="2024-01-31T20:00:00",
            commitments=[_ri(payment_option="Partial Upfront")],
            events=[_launch(count=1)],
        )
        out = _run(tmp_path, scenario)

        files = cur2_parquet_files(out)
        assert [path.parent.name for path in files] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]

        for path in files:
            month = path.parent.name.split("=", 1)[1]
            expected_units = {"2024-01": 4.0, "2024-02": 4.0}[month]
            con, _ = _connect(out)
            try:
                fee_rows = con.execute(
                    f"""
                    SELECT strftime(line_item_usage_start_date AT TIME ZONE 'UTC', '%Y-%m'),
                           reservation_total_reserved_units,
                           reservation_unused_recurring_fee,
                           reservation_unused_amortized_upfront_fee_for_billing_period,
                           line_item_unblended_cost,
                           reservation_amortized_upfront_fee_for_billing_period
                    FROM read_parquet('{path}')
                    WHERE line_item_line_item_type = 'RIFee'
                    """
                ).fetchall()
                covered = con.execute(
                    f"""
                    SELECT count(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
                                      THEN 1 END), abs(
                      sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
                               THEN reservation_effective_cost ELSE 0 END)
                    + sum(CASE WHEN line_item_line_item_type = 'RIFee'
                               THEN reservation_unused_recurring_fee
                                  + reservation_unused_amortized_upfront_fee_for_billing_period
                               ELSE 0 END)
                    - sum(CASE WHEN line_item_line_item_type = 'RIFee'
                               THEN line_item_unblended_cost
                                  + reservation_amortized_upfront_fee_for_billing_period
                               ELSE 0 END))
                    FROM read_parquet('{path}')
                    WHERE line_item_line_item_type IN ('DiscountedUsage', 'RIFee')
                    """
                ).fetchone()
            finally:
                con.close()

            assert len(fee_rows) == 1
            fee_month, total_units, _, _, _, _ = fee_rows[0]
            assert fee_month == month
            # The reservation is active for every hour of the simulated part of
            # this month, whether or not the instance had started billing yet.
            assert float(total_units) == pytest.approx(expected_units)
            assert covered[0] > 0
            assert covered[1] < 1e-6


class TestIdlePeriods:
    """Active commitments bill fees even when no resource runs."""

    def test_idle_hours_still_emit_fees(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=3,
            commitments=[
                _ri(payment_option="Partial Upfront"),
                _sp(hourly_commitment="5"),
            ],
            events=[],
        )
        out = _run(tmp_path, scenario)

        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type IN ('Usage', 'DiscountedUsage')",
            )
            == 0
        )

        ri_fees = _rows(
            out,
            """
            SELECT line_item_unblended_cost,
                   reservation_unused_recurring_fee,
                   reservation_unused_amortized_upfront_fee_for_billing_period,
                   reservation_amortized_upfront_fee_for_billing_period,
                   CAST(reservation_unused_normalized_unit_quantity AS DOUBLE),
                   CAST(reservation_total_reserved_normalized_units AS DOUBLE)
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'RIFee'
            """,
        )
        assert len(ri_fees) == 1
        cost, unused_recurring, unused_upfront, upfront, unused_norm, total_norm = ri_fees[0]
        assert unused_recurring == pytest.approx(cost)
        assert unused_upfront == pytest.approx(upfront)
        assert unused_norm == pytest.approx(total_norm)
        assert total_norm > 0

        sp_fees = _rows(
            out,
            """
            SELECT savings_plan_used_commitment, savings_plan_total_commitment_to_date
            FROM read_parquet('{p}') WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'
            """,
        )
        assert len(sp_fees) == 3
        for used, total in sp_fees:
            assert used == 0.0
            assert total == pytest.approx(5.0)


class TestSharingAndPrecedence:
    """Consolidated billing sharing and RI -> SP -> On-Demand precedence."""

    @pytest.mark.parametrize("sharing_enabled", [True, False], ids=["shared", "isolated"])
    def test_ri_sharing_across_accounts(self, tmp_path: Path, sharing_enabled: bool) -> None:
        accounts = [
            {"id": ACCOUNT, "name": "Payer", "regions": [REGION]},
            {
                "id": MEMBER_ACCOUNT,
                "name": "Member",
                "regions": [REGION],
                "payer_account_id": ACCOUNT,
            },
        ]
        ri = _ri(payment_option="No Upfront")
        ri["owner_account_id"] = ACCOUNT
        ri["sharing_enabled"] = sharing_enabled
        scenario = _scenario(
            duration_hours=4,
            accounts=accounts,
            commitments=[ri],
            events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "m5.large",
                    "account_id": MEMBER_ACCOUNT,
                }
            ],
        )
        out = _run(tmp_path, scenario)

        types = {
            row[0]
            for row in _rows(
                out,
                """
                SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')
                WHERE line_item_usage_account_id = '210987654321'
                """,
            )
        }
        assert types == ({"DiscountedUsage"} if sharing_enabled else {"Usage"})

    def test_ri_then_instance_sp_then_compute_sp_then_on_demand(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=3,
            commitments=[
                _ri(payment_option="No Upfront", discount_rate="0.3"),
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
            events=[_launch(count=4)],
        )
        out = _run(tmp_path, scenario)

        # Each layer covers something: one RI, an EC2 Instance plan and a
        # Compute plan (two distinct plan ARNs), and On-Demand takes the rest.
        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type = 'DiscountedUsage'",
            )
            > 0
        )
        assert (
            _scalar(
                out,
                """
            SELECT count(DISTINCT savings_plan_savings_plan_a_r_n) FROM read_parquet('{p}')
            WHERE line_item_line_item_type = 'SavingsPlanCoveredUsage'
            """,
            )
            == 2
        )
        assert (
            _scalar(
                out,
                "SELECT count(*) FROM read_parquet('{p}') WHERE line_item_line_item_type = 'Usage'",
            )
            > 0
        )


class TestDeterminismAndNetColumns:
    """The renderer is deterministic and its net columns mirror the gross ones."""

    def _scenario(self) -> ScenarioConfig:
        return _scenario(
            duration_hours=6,
            commitments=[
                _ri(payment_option="Partial Upfront", count=1),
                _sp(
                    offering_type="EC2InstanceSavingsPlans",
                    region=REGION,
                    instance_type_family="m5",
                    hourly_commitment="0.2",
                    name="isp",
                ),
                _sp(hourly_commitment="2", name="csp"),
            ],
            events=[_launch(count=2)],
        )

    def test_two_runs_are_identical_and_ids_are_month_prefixed(self, tmp_path: Path) -> None:
        scenario = self._scenario()
        first = _run(tmp_path, scenario, name="first")
        second = _run(tmp_path, scenario, name="second")

        assert read_cur2_table(first).equals(read_cur2_table(second))

        ids = [
            row[0]
            for row in _rows(
                first,
                "SELECT identity_line_item_id FROM read_parquet('{p}') "
                "ORDER BY identity_line_item_id",
            )
        ]
        assert ids == [f"2024-01-{ordinal:09d}" for ordinal in range(1, len(ids) + 1)]
        assert _scalar(
            first,
            "SELECT count(DISTINCT identity_line_item_id) FROM read_parquet('{p}')",
        ) == len(ids)

    def test_net_columns_equal_their_gross_twins(self, tmp_path: Path) -> None:
        out = _run(tmp_path, self._scenario())

        pairs = [
            ("reservation_effective_cost", "reservation_net_effective_cost"),
            (
                "reservation_amortized_upfront_cost_for_usage",
                "reservation_net_amortized_upfront_cost_for_usage",
            ),
            (
                "reservation_recurring_fee_for_usage",
                "reservation_net_recurring_fee_for_usage",
            ),
            ("reservation_upfront_value", "reservation_net_upfront_value"),
            (
                "reservation_amortized_upfront_fee_for_billing_period",
                "reservation_net_amortized_upfront_fee_for_billing_period",
            ),
            (
                "reservation_unused_recurring_fee",
                "reservation_net_unused_recurring_fee",
            ),
            (
                "reservation_unused_amortized_upfront_fee_for_billing_period",
                "reservation_net_unused_amortized_upfront_fee_for_billing_period",
            ),
            (
                "savings_plan_savings_plan_effective_cost",
                "savings_plan_net_savings_plan_effective_cost",
            ),
            (
                "savings_plan_amortized_upfront_commitment_for_billing_period",
                "savings_plan_net_amortized_upfront_commitment_for_billing_period",
            ),
            (
                "savings_plan_recurring_commitment_for_billing_period",
                "savings_plan_net_recurring_commitment_for_billing_period",
            ),
        ]
        for gross, net in pairs:
            mismatches = _scalar(
                out,
                f"""
                SELECT count(*) FROM read_parquet('{{p}}')
                WHERE "{gross}" IS DISTINCT FROM "{net}"
                """,
            )
            assert mismatches == 0, f"{gross} != {net}"
