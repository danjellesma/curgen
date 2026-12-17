"""CUR 2.0 rendering of the scenario's ``discount`` block (issue #18).

A FinOps tool reconciles gross to net by adding the discount line items back to
the after-discount amount, so a bill has to satisfy two things at once: every
``*_net_*`` column is the gross one less the discount, and the discount also
appears as its own negative ``EdpDiscount`` / ``PrivateRateDiscount`` line item.
These tests pin that arithmetic on the Parquet a real
:class:`~curgen.director.FluxDirector` run writes, across the zero-discount,
single-rate, per-service, Marketplace, commitment and daily-aggregation shapes.

Every test runs the real director and reads the written partition, as
``tests/test_commitments_cur2.py`` does, so the assertions are ones a consumer
would run rather than re-derivations of the renderer's own bookkeeping.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig

ACCOUNT = "123456789012"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"


def _scenario(
    *,
    discount: dict[str, Any] | None = None,
    commitments: list[dict[str, Any]] | None = None,
    marketplace: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    hours: int = 3,
    aggregation: bool = False,
) -> ScenarioConfig:
    """Build a small scenario, varying only what a discount test needs.

    The default launch is two ``m5.large`` instances at hour 0 with a 3-hour
    window, so a default run bills two hourly lines per hour.
    """
    data: dict[str, Any] = {
        "scenario_name": "discounts-cur2",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": START,
            "duration_hours": hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "scripted_events": events
        or [{"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "m5.large"}],
        "commitments": commitments or [],
        "marketplace_subscriptions": marketplace or [],
    }
    if discount is not None:
        data["discount"] = discount
    if baseline is not None:
        data["baseline"] = {"resources": baseline}
    if aggregation:
        data["output"] = {"cur": {"aggregation_enabled": True, "hourly_window_days": 1}}
    return ScenarioConfig.model_validate(data)


def _run(tmp_path: Path, scenario: ScenarioConfig, name: str = "run") -> pa.Table:
    """Run the scenario with a CUR 2.0 observer and read the emitted rows back."""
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
    return read_cur2_table(out)


def _totals(table: pa.Table) -> tuple[float, float]:
    """Return ``(sum(line_item_unblended_cost), sum(line_item_net_unblended_cost))``."""
    return (
        float(pc.sum(table.column("line_item_unblended_cost")).as_py()),
        float(pc.sum(table.column("line_item_net_unblended_cost")).as_py()),
    )


def _total_discount(table: pa.Table) -> float:
    """Sum the ``discount_total_discount`` column, treating nulls as zero."""
    return float(pc.sum(pc.fill_null(table.column("discount_total_discount"), 0.0)).as_py())


def _rows(table: pa.Table, line_item_type: str) -> list[dict[str, Any]]:
    """Return the rows of one ``line_item_line_item_type``, in file order."""
    return [row for row in table.to_pylist() if row["line_item_line_item_type"] == line_item_type]


def _charges(table: pa.Table) -> list[dict[str, Any]]:
    """Return every row that is not a discount line item."""
    return [
        row
        for row in table.to_pylist()
        if row["line_item_line_item_type"] not in ("EdpDiscount", "PrivateRateDiscount")
    ]


#: The amortized view of a commitment-bearing bill, as the gross amortized SQL
#: in ``tests/test_commitments_focus.py`` (``_CUR2_AMORTIZED``) defines it, but
#: read column-by-column so each charge can be taken from its ``*_net_*`` twin:
#: on-demand spend from the usage charge, RI-covered hours from the reservation's
#: effective cost, Savings Plan covered hours from the plan's effective cost,
#: unused RI tallies from the ``RIFee``, and the plan's own fees from their
#: commitment columns. Savings Plan covered usage replaces the gross SQL's
#: running ``savings_plan_total_commitment_to_date`` because that cumulative
#: total has no discounted counterpart.
_AMORTIZED_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Usage", ("line_item_net_unblended_cost",)),
    ("DiscountedUsage", ("reservation_net_effective_cost",)),
    ("SavingsPlanCoveredUsage", ("savings_plan_net_savings_plan_effective_cost",)),
    (
        "RIFee",
        (
            "reservation_net_unused_recurring_fee",
            "reservation_net_unused_amortized_upfront_fee_for_billing_period",
        ),
    ),
    (
        "SavingsPlanRecurringFee",
        (
            "savings_plan_net_recurring_commitment_for_billing_period",
            "savings_plan_net_amortized_upfront_commitment_for_billing_period",
        ),
    ),
)


def _amortized(rows: list[dict[str, Any]], *, net: bool) -> float:
    """Sum the amortized view of ``rows``, from the net columns or their gross twins."""
    total = 0.0
    for row in rows:
        for line_item_type, columns in _AMORTIZED_TERMS:
            if row["line_item_line_item_type"] != line_item_type:
                continue
            for column in columns:
                value = row[column if net else column.replace("_net_", "_", 1)]
                total += value or 0.0
    return total


def _assert_reconciles(discounted: pa.Table, plain: pa.Table, rate: float | None = None) -> None:
    """Assert the gross-to-net identity, and that net is ``1 - rate`` of the plain bill.

    ``rate`` is the single fraction every charge loses; pass ``None`` when the run
    mixes rates (a per-service override, an excluded Marketplace row), where that
    relation does not hold even though the row-level identity still must.
    """
    gross, net = _totals(discounted)
    assert net == pytest.approx(gross, abs=1e-9), (
        "net must equal gross once discounts are added back"
    )
    if rate is not None:
        assert net == pytest.approx((1 - rate) * _totals(plain)[0], rel=1e-12)
    # What the discount columns say was saved is exactly what the discount line
    # items bill, which is what a reconciliation adds back.
    billed = sum(
        row["line_item_unblended_cost"]
        for row in _rows(discounted, "EdpDiscount") + _rows(discounted, "PrivateRateDiscount")
    )
    assert _total_discount(discounted) == pytest.approx(billed, abs=1e-9)


class TestDiscountedUsageRows:
    """A single-rate EDP over on-demand usage."""

    def test_net_columns_are_the_gross_columns_less_the_rate(self, tmp_path: Path) -> None:
        """Each ``*_net_*`` column is ``gross * (1 - percent/100)``."""
        table = _run(tmp_path, _scenario(discount={"percent": 10}))

        charges = _charges(table)
        assert charges
        for row in charges:
            assert row["line_item_net_unblended_cost"] == pytest.approx(
                row["line_item_unblended_cost"] * 0.9
            )
            gross_rate = float(row["line_item_unblended_rate"])
            assert row["line_item_net_unblended_rate"] == f"{gross_rate * 0.9:.10f}"

    def test_each_discounted_charge_gets_one_discount_line_item(self, tmp_path: Path) -> None:
        """There is one ``EdpDiscount`` row per charge, immediately after it."""
        table = _run(tmp_path, _scenario(discount={"percent": 10}))

        types = table.column("line_item_line_item_type").to_pylist()
        assert types.count("EdpDiscount") == types.count("Usage")
        for index, line_item_type in enumerate(types):
            if line_item_type == "EdpDiscount":
                assert index > 0
                assert types[index - 1] == "Usage"

    def test_discount_line_item_shape(self, tmp_path: Path) -> None:
        """The discount row mirrors its charge's identity and bills only the discount."""
        table = _run(tmp_path, _scenario(discount={"percent": 10}))
        rows = table.to_pylist()

        for index, row in enumerate(rows):
            if row["line_item_line_item_type"] != "EdpDiscount":
                continue
            charge = rows[index - 1]
            amount = charge["line_item_unblended_cost"] * 0.1

            # Identity and product/service/region columns mirror the charge.
            for column in (
                "bill_billing_entity",
                "bill_billing_period_start_date",
                "bill_billing_period_end_date",
                "bill_payer_account_id",
                "line_item_legal_entity",
                "line_item_product_code",
                "line_item_usage_account_id",
                "line_item_usage_type",
                "line_item_operation",
                "line_item_resource_id",
                "line_item_usage_start_date",
                "line_item_usage_end_date",
                "product_servicecode",
                "product_region_code",
                "product_sku",
                "identity_time_interval",
                "resource_tags",
                "tags",
            ):
                assert row[column] == charge[column], column

            # The discount itself: one negative charge, no usage, no rate.
            assert row["line_item_unblended_cost"] == pytest.approx(-amount)
            assert row["line_item_blended_cost"] == pytest.approx(-amount)
            assert row["line_item_net_unblended_cost"] == 0.0
            assert row["line_item_usage_amount"] == 0.0
            assert row["pricing_public_on_demand_cost"] == 0.0
            for column in (
                "line_item_unblended_rate",
                "line_item_blended_rate",
                "line_item_net_unblended_rate",
                "pricing_public_on_demand_rate",
                # A discount row is an adjustment to a priced SKU, not a priced
                # SKU of its own, so AWS leaves these empty.
                "pricing_rate_code",
                "pricing_rate_id",
                "pricing_term",
            ):
                assert row[column] is None, column
            assert row["line_item_line_item_description"] == "Enterprise Discount Program discount"
            # The discount row carries its saving in its amount, not in the columns.
            assert row["discount_total_discount"] is None
            assert row["discount"] is None
            for column, value in row.items():
                if column.startswith(("reservation_", "savings_plan_")):
                    assert value is None, column
            for column in (
                "pricing_lease_contract_length",
                "pricing_offering_class",
                "pricing_purchase_option",
                "line_item_normalization_factor",
                "line_item_normalized_usage_amount",
            ):
                assert row[column] is None, column

    def test_charges_carry_the_discount_amount_and_map(self, tmp_path: Path) -> None:
        """A discounted charge records its saving in both discount columns."""
        table = _run(tmp_path, _scenario(discount={"percent": 10}))

        for row in _charges(table):
            expected = -row["line_item_unblended_cost"] * 0.1
            assert row["discount_total_discount"] == pytest.approx(expected)
            assert dict(row["discount"]) == pytest.approx({"edp_discount": expected})

    def test_identity_line_item_ids_stay_unique(self, tmp_path: Path) -> None:
        """Discount rows get their own ``identity_line_item_id``."""
        table = _run(tmp_path, _scenario(discount={"percent": 10}))

        ids = table.column("identity_line_item_id").to_pylist()
        assert len(set(ids)) == len(ids)
        assert ids == [f"2024-01-{index:09d}" for index in range(1, len(ids) + 1)]

    def test_gross_to_net_reconciliation_adds_up(self, tmp_path: Path) -> None:
        """Net equals gross, and both are 90% of the same run without a discount."""
        plain = _run(tmp_path, _scenario(), name="plain")
        discounted = _run(tmp_path, _scenario(discount={"percent": 10}), name="discounted")

        _assert_reconciles(discounted, plain, 0.10)


class TestDiscountRates:
    """Per-service overrides."""

    def test_per_service_override_and_zero_override(self, tmp_path: Path) -> None:
        """``ec2`` takes its override; ``ebs: 0`` leaves that service at list price."""
        baseline = [{"service": "ebs", "volume_type": "gp3", "size_gb": 100}]
        scenario = _scenario(
            discount={"percent": 10, "services": {"ec2": 25, "ebs": 0}},
            baseline=baseline,
        )
        table = _run(tmp_path, scenario)

        charges = _charges(table)
        volumes = [row for row in charges if row["line_item_usage_type"].startswith("EBS:")]
        instances = [row for row in charges if row["line_item_usage_type"].startswith("BoxUsage:")]
        assert volumes and instances

        for row in instances:
            assert row["line_item_net_unblended_cost"] == pytest.approx(
                row["line_item_unblended_cost"] * 0.75
            )
            assert row["discount_total_discount"] == pytest.approx(
                -row["line_item_unblended_cost"] * 0.25
            )
        for row in volumes:
            # A zero rate means "not covered": net is the charge, columns stay null.
            assert row["line_item_net_unblended_cost"] == row["line_item_unblended_cost"]
            assert row["discount_total_discount"] is None
            assert row["discount"] is None

        assert len(_rows(table, "EdpDiscount")) == len(instances)
        _assert_reconciles(table, _run(tmp_path, _scenario(baseline=baseline), name="plain"))


class TestMarketplaceRows:
    """Marketplace is excluded unless the scenario opts in."""

    _MARKETPLACE = [
        {
            "name": "acme",
            "product_name": "Acme Observability",
            "seller": "Acme Corp",
            "hourly_fee": "0.5",
        }
    ]

    def test_marketplace_is_excluded_by_default(self, tmp_path: Path) -> None:
        """Third-party rows keep their full price and get no discount row."""
        scenario = _scenario(discount={"percent": 10}, marketplace=self._MARKETPLACE)
        table = _run(tmp_path, scenario)

        marketplace = [
            row for row in _charges(table) if row["bill_billing_entity"] == "AWS Marketplace"
        ]
        assert marketplace
        for row in marketplace:
            assert row["line_item_net_unblended_cost"] == row["line_item_unblended_cost"]
            assert row["discount_total_discount"] is None
        assert len(_rows(table, "EdpDiscount")) == len(_charges(table)) - len(marketplace)
        _assert_reconciles(
            table, _run(tmp_path, _scenario(marketplace=self._MARKETPLACE), name="plain")
        )

    def test_include_marketplace_discounts_third_party_rows(self, tmp_path: Path) -> None:
        """``include_marketplace: true`` applies the default rate to them too."""
        scenario = _scenario(
            discount={"percent": 10, "include_marketplace": True},
            marketplace=self._MARKETPLACE,
        )
        table = _run(tmp_path, scenario)

        marketplace = [
            row for row in _charges(table) if row["bill_billing_entity"] == "AWS Marketplace"
        ]
        assert marketplace
        for row in marketplace:
            assert row["line_item_net_unblended_cost"] == pytest.approx(
                row["line_item_unblended_cost"] * 0.9
            )
            assert row["discount_total_discount"] == pytest.approx(
                -row["line_item_unblended_cost"] * 0.1
            )
        _assert_reconciles(
            table,
            _run(tmp_path, _scenario(marketplace=self._MARKETPLACE), name="plain"),
            0.10,
        )

    def test_private_rate_renders_its_own_vocabulary(self, tmp_path: Path) -> None:
        """``private_rate`` uses ``PrivateRateDiscount`` / ``private_rate_discount``."""
        table = _run(
            tmp_path,
            _scenario(discount={"type": "private_rate", "percent": 4.5}),
        )

        assert _rows(table, "PrivateRateDiscount")
        assert not _rows(table, "EdpDiscount")
        for row in _rows(table, "PrivateRateDiscount"):
            assert row["line_item_line_item_description"] == "Private rate discount"
        for row in _charges(table):
            assert dict(row["discount"]).keys() == {"private_rate_discount"}


class TestCommitments:
    """A run that also holds Reserved Instances and Savings Plans."""

    def test_commitment_run_keeps_the_reconciliation(self, tmp_path: Path) -> None:
        """Fees and amortized effective costs are discounted; covered pairs carry no discount row."""
        commitments = [
            {
                "type": "reserved_instance",
                "region": REGION,
                "instance_type": "m5.large",
                "count": 1,
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.25"),
                "name": "ri",
            },
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": Decimal("0.1"),
                "payment_option": "No Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.1"),
                "name": "sp",
            },
        ]
        plain = _run(tmp_path, _scenario(commitments=commitments), name="plain")
        discounted = _run(
            tmp_path,
            _scenario(commitments=commitments, discount={"percent": 10}),
            name="discounted",
        )

        # A Savings Plan's covered usage and its negation carry the same
        # ``line_item_unblended_cost`` with opposite signs -- that pair already
        # reconciles on its own -- so neither gets discount columns or a discount
        # line item. Every other charge that bills a nonzero amount does.
        for row in _charges(discounted):
            if row["line_item_line_item_type"] in (
                "SavingsPlanCoveredUsage",
                "SavingsPlanNegation",
            ):
                assert row["discount_total_discount"] is None
                assert row["discount"] is None
            elif row["line_item_unblended_cost"] != 0:
                assert row["discount_total_discount"] == pytest.approx(
                    -row["line_item_unblended_cost"] * 0.1
                )

        # The same exception is why a covered hour earns no discount line item:
        # its unblended cost is zero on one side and offset on the other.
        discount_rows = _rows(discounted, "EdpDiscount")
        assert discount_rows
        assert all(row["line_item_unblended_cost"] != 0 for row in discount_rows)

        # Covered usage's effective-cost column is the amortized share of the
        # commitment fee, so the discount reaches it even though the covered
        # charge itself gets no discount row.
        covered = _rows(discounted, "SavingsPlanCoveredUsage")
        assert covered
        for row in covered:
            assert row["savings_plan_net_savings_plan_effective_cost"] == pytest.approx(
                row["savings_plan_savings_plan_effective_cost"] * 0.9
            )
        ri_rows = _rows(discounted, "DiscountedUsage")
        assert ri_rows
        for row in ri_rows:
            assert row["reservation_net_effective_cost"] == pytest.approx(
                row["reservation_effective_cost"] * 0.9
            )

        _assert_reconciles(discounted, plain, 0.10)

    def test_amortized_view_is_discounted_fee_by_fee(self, tmp_path: Path) -> None:
        """The net amortized total is the gross one less the discount, as the commitment SQL reads it."""
        commitments = [
            {
                "type": "reserved_instance",
                "region": REGION,
                "instance_type": "m5.large",
                "count": 1,
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.25"),
                "name": "ri",
            },
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": Decimal("0.1"),
                "payment_option": "No Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.1"),
                "name": "sp",
            },
        ]
        plain = _run(tmp_path, _scenario(commitments=commitments), name="plain").to_pylist()
        discounted = _run(
            tmp_path,
            _scenario(commitments=commitments, discount={"percent": 10}),
            name="discounted",
        ).to_pylist()

        net_total = _amortized(discounted, net=True)
        gross_total = _amortized(discounted, net=False)
        assert net_total > 0
        assert net_total == pytest.approx(gross_total * 0.9)
        # The discount must not move the gross amortized bill: it is the same
        # charges, viewed after the discount.
        assert gross_total == pytest.approx(_amortized(plain, net=True))

    def test_covered_amortized_cost_takes_the_commitments_fee_rate(self, tmp_path: Path) -> None:
        """A per-service override must not split a commitment's fee from what it amortizes into.

        The ``ec2`` override is 10% while the default is 6%. A Savings Plan's
        fee bills under its own ``savingsplans`` service, so it keeps the 6%
        default -- and the covered hours' amortized effective cost, which *is*
        that fee, must be discounted at 6% too, not at the covered usage's 10%.
        """
        commitments = [
            {
                "type": "reserved_instance",
                "region": REGION,
                "instance_type": "m5.large",
                "count": 1,
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.25"),
                "name": "ri",
            },
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": Decimal("0.05"),
                "payment_option": "No Upfront",
                "term": "1yr",
                "discount_rate": Decimal("0.1"),
                "name": "sp",
            },
        ]
        table = _run(
            tmp_path,
            _scenario(
                hours=6,
                commitments=commitments,
                discount={"percent": 6, "services": {"ec2": 10}},
            ),
        )
        rows = table.to_pylist()

        # Savings Plan: fees at the default 6%, and the covered hours -- a
        # fully-used plan's amortization -- at the same 6%.
        sp_fees = [
            row
            for row in rows
            if row["line_item_line_item_type"]
            in ("SavingsPlanRecurringFee", "SavingsPlanUpfrontFee")
        ]
        sp_covered = [
            row for row in rows if row["line_item_line_item_type"] == "SavingsPlanCoveredUsage"
        ]
        assert sp_fees and sp_covered
        for row in sp_fees:
            assert row["line_item_net_unblended_cost"] == pytest.approx(
                row["line_item_unblended_cost"] * 0.94
            )
        for row in sp_covered:
            assert row["savings_plan_net_savings_plan_effective_cost"] == pytest.approx(
                row["savings_plan_savings_plan_effective_cost"] * 0.94
            )

        covered_net_by_hour: dict[Any, float] = {}
        for row in sp_covered:
            hour = row["line_item_usage_start_date"]
            covered_net_by_hour[hour] = (
                covered_net_by_hour.get(hour, 0.0)
                + (row["savings_plan_net_savings_plan_effective_cost"])
            )
        fee_net_by_hour: dict[Any, float] = {}
        for row in sp_fees:
            hour = row["line_item_usage_start_date"]
            fee_net_by_hour[hour] = (
                fee_net_by_hour.get(hour, 0.0)
                + (row["savings_plan_net_recurring_commitment_for_billing_period"] or 0.0)
                + (row["savings_plan_net_amortized_upfront_commitment_for_billing_period"] or 0.0)
            )
        assert covered_net_by_hour
        for hour, covered_net in covered_net_by_hour.items():
            # A fully-used plan's covered hours amortize exactly its fee.
            assert covered_net == pytest.approx(fee_net_by_hour.get(hour, 0.0))

        # Reserved Instance: its fee bills under the service it reserves
        # (``ec2``), so both the fee and the covered hours take the 10% override,
        # and the published RI conservation identity holds on the net columns.
        ri_covered = [row for row in rows if row["line_item_line_item_type"] == "DiscountedUsage"]
        ri_fees = [row for row in rows if row["line_item_line_item_type"] == "RIFee"]
        assert ri_covered and ri_fees
        for row in ri_covered:
            assert row["reservation_net_effective_cost"] == pytest.approx(
                row["reservation_effective_cost"] * 0.9
            )
        amortized_net = sum(row["reservation_net_effective_cost"] for row in ri_covered) + sum(
            (row["reservation_net_unused_recurring_fee"] or 0.0)
            + (row["reservation_net_unused_amortized_upfront_fee_for_billing_period"] or 0.0)
            for row in ri_fees
        )
        fee_columns_net = sum(
            row["line_item_net_unblended_cost"]
            + (row["reservation_net_amortized_upfront_fee_for_billing_period"] or 0.0)
            for row in ri_fees
        )
        assert amortized_net == pytest.approx(fee_columns_net)
        assert amortized_net == pytest.approx(
            0.9
            * (
                sum(row["reservation_effective_cost"] for row in ri_covered)
                + sum(
                    (row["reservation_unused_recurring_fee"] or 0.0)
                    + (row["reservation_unused_amortized_upfront_fee_for_billing_period"] or 0.0)
                    for row in ri_fees
                )
            )
        )


class TestDailyAggregation:
    """An aggregated run discounts each rolled-up row, not each hour."""

    def test_daily_granularity_keeps_the_reconciliation(self, tmp_path: Path) -> None:
        """Daily rows are discounted at the same rate and still reconcile."""
        plain = _run(
            tmp_path,
            _scenario(hours=72, aggregation=True),
            name="plain",
        )
        discounted = _run(
            tmp_path,
            _scenario(hours=72, aggregation=True, discount={"percent": 10}),
            name="discounted",
        )

        charges = _charges(discounted)
        daily = [
            row
            for row in charges
            if row["line_item_usage_end_date"] - row["line_item_usage_start_date"]
            > timedelta(hours=1)
        ]
        assert daily, "the run must produce daily rows before the hourly window"
        assert len(daily) < len(charges), "the last day stays hourly"
        for row in daily:
            assert row["line_item_net_unblended_cost"] == pytest.approx(
                row["line_item_unblended_cost"] * 0.9
            )
        assert len(_rows(discounted, "EdpDiscount")) == len(charges)
        _assert_reconciles(discounted, plain, 0.10)


class TestNoDiscount:
    """A scenario without a ``discount`` block is untouched."""

    def test_absent_discount_leaves_output_undiscounted(self, tmp_path: Path) -> None:
        """Discount columns stay null, net equals gross, and no discount rows appear."""
        table = _run(tmp_path, _scenario(hours=6))

        assert table.num_rows > 0
        assert table.column("discount").null_count == table.num_rows
        assert table.column("discount_total_discount").null_count == table.num_rows
        assert not _rows(table, "EdpDiscount")
        assert not _rows(table, "PrivateRateDiscount")
        assert table.column("line_item_net_unblended_cost").equals(
            table.column("line_item_unblended_cost")
        )
        assert table.column("line_item_net_unblended_rate").equals(
            table.column("line_item_unblended_rate")
        )
        assert _totals(table)[0] == _totals(table)[1]

    def test_a_zero_rate_is_no_discount_at_all(self, tmp_path: Path) -> None:
        """``percent: 0`` with no overrides produces exactly the undiscounted bill."""
        plain = _run(tmp_path, _scenario(), name="plain")
        zero = _run(tmp_path, _scenario(discount={"percent": 0}), name="zero")

        assert zero.num_rows == plain.num_rows
        assert zero.equals(plain)
