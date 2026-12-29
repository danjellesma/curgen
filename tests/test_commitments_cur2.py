"""CUR 2.0 commitment rendering.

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

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.schemas import cur2_schema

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
    granularity: str = "hourly",
    discount: dict[str, Any] | None = None,
) -> ScenarioConfig:
    """Build a scenario from the pieces a commitment test varies."""
    data: dict[str, Any] = {
        "scenario_name": "commitments-cur2",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": start,
            "duration_hours": duration_hours,
            "accounts": accounts or [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "commitments": commitments or [],
        "scripted_events": events or [],
    }
    if granularity != "hourly":
        data["output"] = {"cur": {"granularity": granularity}}
    if discount is not None:
        data["discount"] = discount
    return ScenarioConfig.model_validate(data)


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
    term: str = "1yr",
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
        "term": term,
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
            # Two instances ran from hour 1 to hour 8; the RI covered one from hour 3.
            assert coverage == pytest.approx(5 / 14 * 100, abs=1e-9)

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
            SELECT line_item_line_item_type, line_item_unblended_cost,
                   CAST(line_item_unblended_rate AS DOUBLE), line_item_usage_amount,
                   line_item_usage_type, pricing_unit,
                   savings_plan_payment_option, savings_plan_savings_plan_a_r_n,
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
        (
            _,
            cost,
            rate,
            usage_amount,
            usage_type,
            unit,
            payment,
            arn,
            _,
            _,
            _,
            _,
            desc,
        ) = upfront[0]
        assert payment == "Partial Upfront"
        assert usage_type == "ComputeSP:1yrPartialUpfront"
        assert unit == "Quantity"
        assert usage_amount == pytest.approx(1.0)
        assert rate == pytest.approx(cost)
        assert rate * usage_amount == pytest.approx(cost)
        assert cost == pytest.approx(43.80)
        assert re.fullmatch(
            r"USD \$43\.80 one-time fee for 1 year Partial Upfront Compute Savings Plans "
            r"ID: [1-9]\d{7}",
            desc,
        )
        assert arn.startswith("arn:aws:savingsplans:")
        assert recurring
        for row in recurring:
            (
                _,
                cost,
                rate,
                usage_amount,
                usage_type,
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
            assert usage_type == "ComputeSP:1yrPartialUpfront"
            assert unit == "Hrs"
            assert usage_amount == pytest.approx(1.0)
            assert cost == pytest.approx(recurring_fee)
            assert rate == pytest.approx(cost)
            assert rate * usage_amount == pytest.approx(cost)
            assert amortized + recurring_fee == pytest.approx(total)
            assert 0.0 <= used <= total + 1e-12
            assert arn.startswith("arn:aws:savingsplans:")
            assert desc == "1 year Partial Upfront Compute Savings Plan"

    def test_fargate_spot_is_never_covered_by_a_compute_plan(self, tmp_path: Path) -> None:
        """Fargate Spot bills the same usage type as on-demand Fargate.

        Only ``product_attributes["spot"]`` tells them apart, so losing it on the
        way to the allocator would discount usage AWS never discounts.
        """
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=3,
                commitments=[_sp(hourly_commitment="1", discount_rate="0.2")],
                events=[
                    {"hour": 0, "action": "create_ecs_clusters", "count": 1, "cluster_name": "c"},
                    {
                        "hour": 0,
                        "action": "create_ecs_services",
                        "count": 1,
                        "cluster_name": "c",
                        "task_definition": "t:1",
                        "desired_size": 1,
                        "launch_type": "FARGATE_SPOT",
                    },
                ],
            ),
        )

        assert _rows(
            out,
            """
            SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')
            WHERE line_item_product_code = 'AmazonECS'
            """,
        ) == [("Usage",)]
        assert (
            _scalar(
                out,
                """
                SELECT sum(savings_plan_used_commitment) FROM read_parquet('{p}')
                WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'
                """,
            )
            == 0.0
        )

    @pytest.mark.parametrize("term", ["1yr", "3yr"])
    @pytest.mark.parametrize("payment_option", ["No Upfront", "Partial Upfront", "All Upfront"])
    @pytest.mark.parametrize("offering_type", ["ComputeSavingsPlans", "EC2InstanceSavingsPlans"])
    def test_fee_rows_follow_aws_shape(
        self,
        tmp_path: Path,
        offering_type: str,
        term: str,
        payment_option: str,
    ) -> None:
        region = "us-east-2"
        is_ec2_plan = offering_type == "EC2InstanceSavingsPlans"
        scenario = _scenario(
            duration_hours=3,
            accounts=[{"id": ACCOUNT, "name": "Production", "regions": [region]}],
            commitments=[
                _sp(
                    offering_type=offering_type,
                    hourly_commitment="0.30",
                    payment_option=payment_option,
                    term=term,
                    region=region if is_ec2_plan else None,
                    instance_type_family="t3" if is_ec2_plan else None,
                    start_hour=1,
                )
            ],
            events=[_launch(instance_type="t3.medium")],
            discount={"type": "edp", "percent": 10},
        )
        out = _run(tmp_path, scenario)

        compact = payment_option.replace(" ", "")
        term_label = "1 year" if term == "1yr" else "3 year"
        if is_ec2_plan:
            usage_type = f"USE2-EC2SP:t3.{term}{compact}"
            phrase = f"{term_label} {payment_option} t3 EC2 Instance Savings Plan in {region}"
            upfront_plan = (
                f"{term[0]}-year {payment_option} {region} T3 Instance Type EC2 Savings Plans"
            )
        else:
            usage_type = f"ComputeSP:{term}{compact}"
            phrase = f"{term_label} {payment_option} Compute Savings Plan"
            upfront_plan = f"{term_label} {payment_option} Compute Savings Plans"

        rows = _rows(
            out,
            """
            SELECT line_item_line_item_type, line_item_usage_type, pricing_unit,
                   line_item_usage_amount, CAST(line_item_unblended_rate AS DOUBLE),
                   line_item_unblended_cost, line_item_net_unblended_cost,
                   line_item_line_item_description, discount_total_discount
            FROM read_parquet('{p}')
            WHERE line_item_line_item_type LIKE 'SavingsPlan%Fee'
            """,
        )
        recurring = [row for row in rows if row[0] == "SavingsPlanRecurringFee"]
        upfront = [row for row in rows if row[0] == "SavingsPlanUpfrontFee"]

        expected_recurring = {
            "No Upfront": 0.30,
            "Partial Upfront": 0.15,
            "All Upfront": 0.0,
        }[payment_option]
        assert len(recurring) == 2
        for line_type, usage, unit, qty, rate, cost, net, desc, discount in recurring:
            assert line_type == "SavingsPlanRecurringFee"
            assert usage == usage_type
            assert unit == "Hrs"
            assert qty == pytest.approx(1.0)
            assert cost == pytest.approx(expected_recurring)
            assert rate == pytest.approx(cost)
            assert rate * qty == pytest.approx(cost, rel=1e-9, abs=1e-9)
            assert desc == phrase
            if expected_recurring > 0:
                assert net == pytest.approx(cost * 0.90)
                assert discount == pytest.approx(-cost * 0.10)
            else:
                assert net == pytest.approx(0.0)
                assert discount is None

        if payment_option == "No Upfront":
            assert upfront == []
            return
        assert len(upfront) == 1
        term_hours = 8760 if term == "1yr" else 26280
        expected_upfront = (0.30 if payment_option == "All Upfront" else 0.15) * term_hours
        line_type, usage, unit, qty, rate, cost, net, desc, discount = upfront[0]
        assert line_type == "SavingsPlanUpfrontFee"
        assert usage == usage_type
        assert unit == "Quantity"
        assert qty == pytest.approx(1.0)
        assert cost == pytest.approx(expected_upfront)
        assert rate == pytest.approx(cost)
        assert rate * qty == pytest.approx(cost, rel=1e-9, abs=1e-9)
        expected_desc = f"USD ${expected_upfront:.2f} one-time fee for {upfront_plan} ID: "
        assert re.fullmatch(re.escape(expected_desc) + r"[1-9]\d{7}", desc)
        assert net == pytest.approx(cost * 0.90)
        assert discount == pytest.approx(-cost * 0.10)

    def test_all_upfront_recurring_fee_is_one_hour_at_a_zero_rate(self, tmp_path: Path) -> None:
        """AWS still writes the hourly row when the whole plan was paid upfront."""
        out = _run(
            tmp_path,
            _scenario(
                duration_hours=3,
                commitments=[_sp(hourly_commitment="0.30", payment_option="All Upfront")],
                events=[_launch(count=1)],
            ),
        )

        assert _rows(
            out,
            """
            SELECT line_item_line_item_description, line_item_usage_amount, pricing_unit,
                   line_item_unblended_rate, line_item_unblended_cost, count(*)
            FROM read_parquet('{p}')
            WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'
            GROUP BY ALL
            """,
        ) == [("1 year All Upfront Compute Savings Plan", 1.0, "Hrs", "0.0000000000", 0.0, 3)]

    def test_upfront_fee_plan_id_belongs_to_the_plan(self, tmp_path: Path) -> None:
        """Two plans on the same terms have different IDs, and a rerun repeats them."""

        def plan_ids(output: Path) -> dict[str, str]:
            output.mkdir()
            scenario = _scenario(
                duration_hours=3,
                commitments=[
                    _sp(payment_option="All Upfront", name=name, start_hour=1)
                    for name in ("first", "second")
                ],
                events=[_launch(count=1)],
            )
            rows = _rows(
                _run(output, scenario),
                """
                SELECT savings_plan_savings_plan_a_r_n, line_item_line_item_description
                FROM read_parquet('{p}')
                WHERE line_item_line_item_type = 'SavingsPlanUpfrontFee'
                """,
            )
            return {arn: desc.rsplit("ID: ", 1)[1] for arn, desc in rows}

        first_run = plan_ids(tmp_path / "a")
        assert len(set(first_run.values())) == 2
        assert plan_ids(tmp_path / "b") == first_run

    def test_daily_recurring_fee_quantity_is_hours_and_rate_stays_hourly(
        self, tmp_path: Path
    ) -> None:
        region = "us-east-2"
        scenario = _scenario(
            duration_hours=24,
            accounts=[{"id": ACCOUNT, "name": "Production", "regions": [region]}],
            commitments=[
                _sp(
                    offering_type="ComputeSavingsPlans",
                    hourly_commitment="0.30",
                    payment_option="No Upfront",
                    term="1yr",
                    name="csp",
                    start_hour=0,
                ),
                _sp(
                    offering_type="EC2InstanceSavingsPlans",
                    region=region,
                    instance_type_family="t3",
                    hourly_commitment="0.20",
                    payment_option="Partial Upfront",
                    term="3yr",
                    name="isp",
                    start_hour=0,
                ),
            ],
            events=[_launch(instance_type="t3.medium")],
            granularity="daily",
            discount={"type": "edp", "percent": 10},
        )
        out = _run(tmp_path, scenario)

        rows = _rows(
            out,
            """
            SELECT line_item_line_item_type, line_item_usage_type, pricing_unit,
                   line_item_usage_amount, CAST(line_item_unblended_rate AS DOUBLE),
                   line_item_unblended_cost, line_item_line_item_description,
                   savings_plan_total_commitment_to_date
            FROM read_parquet('{p}')
            WHERE line_item_line_item_type LIKE 'SavingsPlan%Fee'
            ORDER BY line_item_line_item_type, line_item_usage_type
            """,
        )
        recurring = {row[1]: row for row in rows if row[0] == "SavingsPlanRecurringFee"}
        upfront = [row for row in rows if row[0] == "SavingsPlanUpfrontFee"]
        assert len(recurring) == 2
        assert len(upfront) == 1

        compute = recurring["ComputeSP:1yrNoUpfront"]
        assert compute[2] == "Hrs"
        assert compute[3] == pytest.approx(24.0)
        assert compute[4] == pytest.approx(0.30)
        assert compute[5] == pytest.approx(7.20)
        assert compute[4] * compute[3] == pytest.approx(compute[5], rel=1e-9, abs=1e-9)
        assert compute[6] == "1 year No Upfront Compute Savings Plan"
        # The commitment columns still roll up exactly as before.
        assert compute[7] == pytest.approx(7.20)

        instance = recurring["USE2-EC2SP:t3.3yrPartialUpfront"]
        assert instance[2] == "Hrs"
        assert instance[3] == pytest.approx(24.0)
        assert instance[4] == pytest.approx(0.10)
        assert instance[5] == pytest.approx(2.40)
        assert instance[4] * instance[3] == pytest.approx(instance[5], rel=1e-9, abs=1e-9)
        assert instance[6] == ("3 year Partial Upfront t3 EC2 Instance Savings Plan in us-east-2")
        assert instance[7] == pytest.approx(4.80)

        (
            line_type,
            usage,
            unit,
            qty,
            rate,
            cost,
            desc,
            total,
        ) = upfront[0]
        assert line_type == "SavingsPlanUpfrontFee"
        assert usage == "USE2-EC2SP:t3.3yrPartialUpfront"
        assert unit == "Quantity"
        assert qty == pytest.approx(1.0)
        assert rate == pytest.approx(2628.00)
        assert cost == pytest.approx(2628.00)
        assert rate * qty == pytest.approx(cost, rel=1e-9, abs=1e-9)
        assert re.fullmatch(
            r"USD \$2628\.00 one-time fee for "
            r"3-year Partial Upfront us-east-2 T3 Instance Type EC2 Savings Plans ID: [1-9]\d{7}",
            desc,
        )
        assert total == pytest.approx(0.20)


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
            con, _ = _connect(out)
            try:
                fee_rows = con.execute(
                    f"""
                    SELECT strftime(line_item_usage_start_date AT TIME ZONE 'UTC', '%Y-%m'),
                           reservation_total_reserved_units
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
            fee_month, total_units = fee_rows[0]
            assert fee_month == month
            # The reservation is active for every hour of the simulated part of
            # this month, whether or not the instance had started billing yet.
            assert float(total_units) == 4.0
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
        """Each layer takes exactly what its commitment buys and passes the rest on."""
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

        od_rate = float(PricingLoader().price_ec2(instance_type="m5.large", region=REGION)[0].rate)
        by_instance_plan = 0.05 / (od_rate * 0.8)
        by_compute_plan = 0.1 / (od_rate * 0.9)
        layers = _rows(
            out,
            """
            SELECT sum(line_item_usage_amount)
              FILTER (line_item_line_item_type = 'DiscountedUsage'),
            sum(line_item_usage_amount)
              FILTER (line_item_line_item_type = 'SavingsPlanCoveredUsage'
                      AND savings_plan_offering_type = 'EC2InstanceSavingsPlans'),
            sum(line_item_usage_amount)
              FILTER (line_item_line_item_type = 'SavingsPlanCoveredUsage'
                      AND savings_plan_offering_type = 'ComputeSavingsPlans'),
            sum(line_item_usage_amount) FILTER (line_item_line_item_type = 'Usage')
            FROM read_parquet('{p}')
            WHERE line_item_usage_type = 'BoxUsage:m5.large'
              AND line_item_line_item_type != 'RIFee'
            GROUP BY line_item_usage_start_date
            """,
        )
        assert len(layers) == 2
        for quantities in layers:
            assert list(quantities) == pytest.approx(
                [1, by_instance_plan, by_compute_plan, 3 - by_instance_plan - by_compute_plan]
            )


class TestDeterminismAndNetColumns:
    """The renderer is deterministic and its net columns follow the discount declaration."""

    def _scenario_kwargs(self) -> dict[str, Any]:
        return {
            "duration_hours": 6,
            "commitments": [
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
            "events": [_launch(count=2)],
        }

    def _scenario(self) -> ScenarioConfig:
        return _scenario(**self._scenario_kwargs())

    def test_two_runs_are_identical_and_ids_are_stable_hashes(self, tmp_path: Path) -> None:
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
        assert ids
        assert all(re.fullmatch(r"[a-z2-7]{52}", line_id) for line_id in ids)
        assert _scalar(
            first,
            "SELECT count(*) FROM (SELECT DISTINCT identity_line_item_id, "
            "identity_time_interval FROM read_parquet('{p}'))",
        ) == len(ids)

    def test_net_columns_are_null_without_a_discount_and_scale_with_one(
        self, tmp_path: Path
    ) -> None:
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
        plain = _run(tmp_path, self._scenario(), name="plain")
        for _gross, net in pairs:
            assert (
                _scalar(
                    plain,
                    f"SELECT count(*) FROM read_parquet('{{p}}') WHERE \"{net}\" IS NOT NULL",
                )
                == 0
            ), net

        discounted = _run(
            tmp_path, _scenario(discount={"percent": 10}, **self._scenario_kwargs()), name="disc"
        )
        valued = 0
        for gross, net in pairs:
            mismatches = _scalar(
                discounted,
                f"""
                SELECT count(*) FROM read_parquet('{{p}}')
                WHERE "{net}" IS NOT NULL
                  AND abs("{net}" - "{gross}" * 0.9) > 1e-9
                """,
            )
            assert mismatches == 0, f"{gross} != {net}"
            valued += _scalar(
                discounted,
                f"SELECT count(*) FROM read_parquet('{{p}}') WHERE \"{net}\" IS NOT NULL",
            )
        assert valued > 0
