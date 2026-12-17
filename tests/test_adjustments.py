"""Credits, refunds and tax line items in CUR 2.0, FOCUS and ground truth (issue #17).

A CUR 2.0 invoice does not stop at charges, and FOCUS carries the same three
adjustments as charge categories. These tests pin the contract every consumer
depends on:

* the scenario model rejects a credit, refund or tax entry that could never
  bill as declared;
* one shared calculation turns base costs into adjustment records, so all three
  renderers agree to the cent;
* CUR 2.0 emits ``Credit``, ``Refund`` and ``Tax`` line items with the right
  bill type, tax type, description and charge period; FOCUS emits ``Credit``,
  ``Adjustment`` and ``Tax`` rows with the FOCUS-conformant nulls;
* ground truth gains ``billing_adjustment`` records while its hourly
  checkpoints keep meaning "charges before adjustments";
* daily and aggregated fidelity reproduces the hourly adjustment rows exactly;
* a scenario with none of the three lists is byte-identical to the same
  scenario with empty ones, and takes the untouched fast path;
* a scenario that also declares a discount still agrees across all three
  renderers, because every base is the charge *after* the discount, and an
  upfront fee's discount still never becomes credit-eligible.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
from pydantic import ValidationError

from curgen.adjustments import (
    AWS_BILLING_ENTITY,
    AdjustmentRecord,
    AdjustmentState,
    BaseCostAccumulator,
    ResolvedAdjustments,
    compute_adjustments,
    initial_state,
    resolve_adjustments,
    validate_refund_resources,
)
from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.focus_files import focus_parquet_files
from curgen.focus_metadata import focus_service_info
from curgen.marketplace import MARKETPLACE_BILLING_ENTITY, resolve_marketplace_subscriptions
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver, write_focus_thinness_readme
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario, resolve_payer_account_ids

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "billing_adjustments.yaml"
PROD = "100000000001"
STAGING = "100000000002"
TOLERANCE = 1e-6

JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)

#: CUR line-item type -> FOCUS charge category -> ground-truth category.
CUR_TYPES = {"credit": "Credit", "refund": "Refund", "tax": "Tax"}
FOCUS_CATEGORIES = {"credit": "Credit", "refund": "Adjustment", "tax": "Tax"}
ADJUSTMENT_TYPES = ("Credit", "Refund", "Tax")


# --------------------------------------------------------------------------- helpers


def _simulation(start: str, hours: int = 48) -> dict[str, Any]:
    """A one-account simulation block starting at ``start``."""
    return {**_raw()["simulation"], "start_date": start, "duration_hours": hours}


def _raw(**overrides: Any) -> dict[str, Any]:
    """A raw one-account scenario, with top-level keys replaced by ``overrides``."""
    raw: dict[str, Any] = {
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": [{"id": PROD, "name": "Prod", "regions": ["us-east-1"]}],
        },
    }
    raw.update(overrides)
    return raw


TWO_ACCOUNTS = [
    {"id": PROD, "name": "Prod", "regions": ["us-east-1"]},
    {"id": STAGING, "name": "Staging", "regions": ["us-east-1"]},
]


def _config(**overrides: Any) -> ScenarioConfig:
    """Validate a raw scenario built by :func:`_raw`."""
    return ScenarioConfig.model_validate(_raw(**overrides))


def _resolved(**overrides: Any) -> ResolvedAdjustments:
    """Resolve adjustments from a raw scenario built by :func:`_raw`."""
    return resolve_adjustments(_config(**overrides))


def _run(
    scenario: ScenarioConfig,
    output_dir: Path,
    *,
    focus_versions: list[str] | None = None,
) -> Path:
    """Run ``scenario`` with every observer wired exactly as the CLI wires them."""
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        FocusObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
            versions=focus_versions,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
            adjustments=resolve_adjustments(scenario),
            simulation=scenario.simulation,
            discount=resolve_discount(scenario),
        )
    )
    director.run()
    return output_dir


def _query(root: Path, table: str, sql: str, version: str = "1.5") -> list[tuple[Any, ...]]:
    """Run ``sql`` against the run's CUR 2.0 or one FOCUS version's rows."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    try:
        if table == "cur":
            source = f"read_parquet('{root}/cur2/data/*/*.parquet', hive_partitioning=true)"
        else:
            source = (
                f"read_parquet('{root}/focus/data/*/curgen-focus-v{version.replace('.', '_')}"
                ".parquet', hive_partitioning=true)"
            )
        con.execute(f"CREATE VIEW {table} AS SELECT * FROM {source}")
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _cur(root: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run ``sql`` against the run's CUR 2.0 rows."""
    return _query(root, "cur", sql)


def _focus(root: Path, sql: str, version: str = "1.5") -> list[tuple[Any, ...]]:
    """Run ``sql`` against one FOCUS version's rows."""
    return _query(root, "focus", sql, version=version)


def _ground_truth(root: Path) -> list[dict[str, Any]]:
    """Every ground-truth record, in file then line order."""
    return [
        json.loads(line)
        for path in sorted((root / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def _adjustment_records(root: Path) -> list[dict[str, Any]]:
    """Every ground-truth ``billing_adjustment`` record."""
    return [r for r in _ground_truth(root) if r["event_type"] == "billing_adjustment"]


def _cur_totals(root: Path) -> dict[str, float]:
    """Charges and adjustments, summed per CUR line-item type."""
    return {
        str(name): float(total or 0)
        for name, total in _cur(
            root,
            "SELECT line_item_line_item_type, sum(line_item_unblended_cost) FROM cur GROUP BY 1",
        )
    }


def _focus_totals(root: Path) -> dict[str, float]:
    """Charges and adjustments, summed per FOCUS charge category."""
    return {
        str(name): float(total or 0)
        for name, total in _focus(
            root, "SELECT ChargeCategory, sum(BilledCost) FROM focus GROUP BY 1"
        )
    }


def _gt_totals(root: Path) -> dict[str, float]:
    """Adjustment amounts summed per ground-truth category."""
    totals = {"credit": 0.0, "refund": 0.0, "tax": 0.0}
    for record in _adjustment_records(root):
        totals[record["category"]] += float(record["amount"])
    return totals


def _charge(
    accumulator: BaseCostAccumulator,
    *,
    account_id: str = PROD,
    product_code: str = "AmazonEC2",
    day: date = date(2024, 1, 2),
    amount: str = "10",
    eligible: str | None = None,
    billing_entity: str = AWS_BILLING_ENTITY,
    period_start: datetime = JAN,
    resource_id: str | None = None,
) -> None:
    """Add one base-cost bucket, defaulting ``eligible`` to the full charge."""
    accumulator.add(
        period_start=period_start,
        account_id=account_id,
        product_code=product_code,
        billing_entity=billing_entity,
        usage_date=day,
        amount=Decimal(amount),
        eligible=Decimal(eligible if eligible is not None else amount),
        resource_id=resource_id,
    )


def _compute(
    adjustments: ResolvedAdjustments,
    accumulator: BaseCostAccumulator,
    *,
    period: tuple[datetime, datetime] = (JAN, FEB),
    state: AdjustmentState | None = None,
    run: tuple[datetime, datetime] = (JAN, MAR),
) -> tuple[list[AdjustmentRecord], AdjustmentState]:
    """Compute one period's records from an accumulator."""
    records, outgoing = compute_adjustments(
        adjustments,
        period_start=period[0],
        period_end=period[1],
        run_start=run[0],
        run_end=run[1],
        costs=accumulator.costs,
        state=state if state is not None else initial_state(adjustments),
    )
    return records, outgoing


# --------------------------------------------------------------------------- scenario model


class TestScenarioValidation:
    """Mistakes that would bill nothing, or the wrong thing, fail at load time."""

    def test_credit_amount_must_be_positive(self) -> None:
        with pytest.raises(ValidationError, match="greater than 0"):
            _config(credits=[{"name": "c", "amount": "0"}])

    def test_credit_names_are_unique(self) -> None:
        credit = {"name": "c", "amount": "1"}
        with pytest.raises(ValidationError, match="credit names must be unique"):
            _config(credits=[credit, credit])

    def test_refund_names_are_unique(self) -> None:
        refund = {
            "name": "r",
            "amount": "1",
            "date": "2024-01-02",
            "account_id": PROD,
            "product_code": "AmazonEC2",
        }
        with pytest.raises(ValidationError, match="refund names must be unique"):
            _config(refunds=[refund, refund])

    def test_credit_start_must_be_inside_the_run(self) -> None:
        with pytest.raises(ValidationError, match="outside the run"):
            _config(credits=[{"name": "c", "amount": "1", "start": "2023-12-31"}])
        with pytest.raises(ValidationError, match="outside the run"):
            _config(credits=[{"name": "c", "amount": "1", "start": "2024-01-03"}])

    def test_credit_expiry_must_follow_its_start(self) -> None:
        with pytest.raises(ValidationError, match="expiry is exclusive"):
            _config(
                credits=[
                    {"name": "c", "amount": "1", "start": "2024-01-02", "expires": "2024-01-02"}
                ]
            )

    def test_credit_filters_must_name_declared_accounts(self) -> None:
        with pytest.raises(ValidationError, match="not a declared account id"):
            _config(credits=[{"name": "c", "amount": "1", "account_ids": ["999999999999"]}])

    def test_refund_account_must_be_declared(self) -> None:
        with pytest.raises(ValidationError, match="not a declared account id"):
            _config(
                refunds=[
                    {
                        "name": "r",
                        "amount": "1",
                        "date": "2024-01-02",
                        "account_id": "999999999999",
                        "product_code": "AmazonEC2",
                    }
                ]
            )

    def test_refund_date_must_be_inside_the_run(self) -> None:
        refund = {
            "name": "r",
            "amount": "1",
            "date": "2024-01-03",
            "account_id": PROD,
            "product_code": "AmazonEC2",
        }
        with pytest.raises(ValidationError, match="outside the run"):
            _config(refunds=[refund])

    def test_tax_rate_must_be_a_fraction(self) -> None:
        with pytest.raises(ValidationError, match="less than 1"):
            _config(tax=[{"tax_type": "VAT", "rate": "1"}])
        with pytest.raises(ValidationError, match="greater than 0"):
            _config(tax=[{"tax_type": "VAT", "rate": "0"}])

    def test_tax_billing_entity_is_restricted(self) -> None:
        with pytest.raises(ValidationError):
            _config(tax=[{"tax_type": "VAT", "rate": "0.2", "billing_entity": "Seller"}])

    def test_unknown_keys_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            _config(credits=[{"name": "c", "amount": "1", "expiry": "2024-02-01"}])


class TestResolution:
    """Resolved entries fill defaults deterministically and keep declaration order."""

    def test_credit_defaults_to_the_run_start(self) -> None:
        (credit,) = _resolved(credits=[{"name": "c", "amount": "5"}]).credits
        assert credit.start == date(2024, 1, 1)
        assert credit.expires is None
        assert credit.account_ids is None
        assert credit.product_codes is None
        assert credit.amount == Decimal(5)

    def test_filters_become_sets_and_order_is_declaration_order(self) -> None:
        resolved = _resolved(
            credits=[
                {"name": "b", "amount": "1", "account_ids": [PROD]},
                {"name": "a", "amount": "1"},
            ]
        )
        assert [credit.name for credit in resolved.credits] == ["b", "a"]
        assert resolved.credits[0].account_ids == frozenset({PROD})
        # Same inputs, same resolution: nothing here draws on run randomness.
        assert (
            resolve_adjustments(
                _config(
                    credits=[
                        {"name": "b", "amount": "1", "account_ids": [PROD]},
                        {"name": "a", "amount": "1"},
                    ]
                )
            )
            == resolved
        )

    def test_empty_means_no_adjustments(self) -> None:
        assert _resolved().is_empty
        assert not resolve_adjustments(load_scenario(str(SCENARIO_PATH))).is_empty


# --------------------------------------------------------------------------- calculation


class TestCreditCalculation:
    """The shared calculation applies credits the way the issue specifies."""

    def test_a_credit_is_capped_by_the_eligible_cost(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "100"}])
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, state = _compute(adjustments, accumulator)

        (credit,) = records
        assert credit.category == "credit"
        assert credit.amount == Decimal("-10.000000")
        assert state.balances == (Decimal("90"),)

    def test_a_credit_never_exceeds_its_balance(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "4"}])
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, state = _compute(adjustments, accumulator)

        (credit,) = records
        assert credit.amount == Decimal("-4.000000")
        assert state.balances == (Decimal("0"),)

    def test_two_credits_cannot_use_the_same_cost(self) -> None:
        adjustments = _resolved(
            credits=[{"name": "first", "amount": "100"}, {"name": "second", "amount": "100"}]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, _ = _compute(adjustments, accumulator)

        assert [(record.name, record.amount) for record in records] == [
            ("first", Decimal("-10.000000"))
        ]

    def test_soonest_expiring_credit_is_applied_first(self) -> None:
        adjustments = _resolved(
            credits=[
                {"name": "later", "amount": "100"},
                {"name": "sooner", "amount": "100", "expires": "2024-01-10"},
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, _ = _compute(adjustments, accumulator)

        assert [(record.name, record.amount) for record in records] == [
            ("sooner", Decimal("-10.000000"))
        ]

    def test_declaration_order_breaks_an_expiry_tie(self) -> None:
        adjustments = _resolved(
            credits=[
                {"name": "first", "amount": "4", "expires": "2024-01-10"},
                {"name": "second", "amount": "100", "expires": "2024-01-10"},
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, _ = _compute(adjustments, accumulator)

        assert [(record.name, record.amount) for record in records] == [
            ("first", Decimal("-4.000000")),
            ("second", Decimal("-6.000000")),
        ]

    def test_account_and_product_filters_limit_eligibility(self) -> None:
        adjustments = _resolved(
            credits=[
                {
                    "name": "prod-ec2",
                    "amount": "100",
                    "account_ids": [PROD],
                    "product_codes": ["AmazonEC2"],
                }
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, account_id=PROD, product_code="AmazonEC2", amount="10")
        _charge(accumulator, account_id=STAGING, product_code="AmazonEC2", amount="5")
        _charge(accumulator, account_id=PROD, product_code="AmazonS3", amount="5")

        records, _ = _compute(adjustments, accumulator)

        assert [(record.account_id, record.product_code, record.amount) for record in records] == [
            (PROD, "AmazonEC2", Decimal("-10.000000"))
        ]

    def test_usage_before_start_or_at_expiry_is_ineligible(self) -> None:
        adjustments = _resolved(
            credits=[{"name": "c", "amount": "100", "start": "2024-01-02", "expires": "2024-01-03"}]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, day=date(2024, 1, 1), amount="3", eligible="3")
        _charge(accumulator, day=date(2024, 1, 2), amount="4", eligible="4")
        _charge(accumulator, day=date(2024, 1, 3), amount="5", eligible="5")

        records, _ = _compute(adjustments, accumulator)

        (credit,) = records
        assert credit.amount == Decimal("-4.000000")

    def test_upfront_fees_are_not_eligible(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "100"}])
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="6")

        records, _ = _compute(adjustments, accumulator)

        (credit,) = records
        assert credit.amount == Decimal("-6.000000")

    def test_marketplace_charges_are_not_eligible(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "100"}])
        accumulator = BaseCostAccumulator()
        _charge(
            accumulator,
            billing_entity=MARKETPLACE_BILLING_ENTITY,
            product_code="listingcode",
            amount="10",
            eligible="0",
        )

        records, _ = _compute(adjustments, accumulator)

        assert records == []

    def test_balance_carries_across_billing_periods(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "20"}])
        accumulator = BaseCostAccumulator()
        _charge(accumulator, day=date(2024, 1, 5), amount="8", eligible="8")
        _charge(accumulator, day=date(2024, 2, 5), amount="9", eligible="9", period_start=FEB)

        january, january_state = _compute(adjustments, accumulator)
        february, february_state = _compute(
            adjustments, accumulator, period=(FEB, MAR), state=january_state
        )

        assert [record.amount for record in january] == [Decimal("-8.000000")]
        assert [record.amount for record in february] == [Decimal("-9.000000")]
        assert february_state.balances == (Decimal("3"),)

    def test_one_record_per_period_credit_account_and_product(self) -> None:
        adjustments = _resolved(credits=[{"name": "c", "amount": "100"}])
        accumulator = BaseCostAccumulator()
        _charge(accumulator, day=date(2024, 1, 2), amount="3", eligible="3")
        _charge(accumulator, day=date(2024, 1, 3), amount="4", eligible="4")
        _charge(
            accumulator, day=date(2024, 1, 4), product_code="AmazonS3", amount="5", eligible="5"
        )

        records, _ = _compute(adjustments, accumulator)

        assert {(record.product_code, record.amount) for record in records} == {
            ("AmazonEC2", Decimal("-7.000000")),
            ("AmazonS3", Decimal("-5.000000")),
        }


class TestRefundCalculation:
    """Refunds are one-off negatives dated inside the period, with optional resources."""

    def test_a_refund_is_a_negative_record_on_its_date(self) -> None:
        adjustments = _resolved(
            refunds=[
                {
                    "name": "goodwill",
                    "amount": "1.5",
                    "date": "2024-01-02",
                    "account_id": PROD,
                    "product_code": "AmazonEC2",
                }
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator)

        records, _ = _compute(adjustments, accumulator)

        (refund,) = records
        assert refund.category == "refund"
        assert refund.amount == Decimal("-1.500000")
        assert refund.usage_start == datetime(2024, 1, 2, tzinfo=UTC)
        assert refund.usage_end == datetime(2024, 1, 2, 1, tzinfo=UTC)
        assert refund.billing_entity == AWS_BILLING_ENTITY
        assert refund.description == "goodwill"

    def test_a_refund_in_another_period_is_not_billed_here(self) -> None:
        adjustments = resolve_adjustments(
            ScenarioConfig.model_validate(
                _raw(
                    simulation={
                        "start_date": "2024-01-01T00:00:00",
                        "duration_hours": 960,
                        "accounts": [{"id": PROD, "name": "Prod", "regions": ["us-east-1"]}],
                    },
                    refunds=[
                        {
                            "name": "r",
                            "amount": "1",
                            "date": "2024-02-04",
                            "account_id": PROD,
                            "product_code": "AmazonEC2",
                        }
                    ],
                )
            )
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator)

        assert _compute(adjustments, accumulator)[0] == []

    def test_a_refund_resource_must_have_billed(self) -> None:
        adjustments = _resolved(
            refunds=[
                {
                    "name": "r",
                    "amount": "1",
                    "date": "2024-01-02",
                    "account_id": PROD,
                    "product_code": "AmazonEC2",
                    "resource_id": "i-0123456789",
                }
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, resource_id="i-0123456789")

        validate_refund_resources(adjustments, accumulator.resources)

        with pytest.raises(ValueError, match="is not billed to account"):
            validate_refund_resources(adjustments, set())


class TestTaxCalculation:
    """Tax applies a rate to the period's net base, per billing entity."""

    def test_tax_is_charged_on_the_net_base(self) -> None:
        adjustments = _resolved(
            credits=[{"name": "c", "amount": "2"}],
            refunds=[
                {
                    "name": "r",
                    "amount": "1",
                    "date": "2024-01-02",
                    "account_id": PROD,
                    "product_code": "AmazonEC2",
                }
            ],
            tax=[{"tax_type": "USSalesTax", "rate": "0.1"}],
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, _ = _compute(adjustments, accumulator)

        tax = [record for record in records if record.category == "tax"]
        assert [(record.tax_type, record.amount) for record in tax] == [
            ("USSalesTax", Decimal("0.700000"))
        ]

    def test_no_tax_row_when_the_base_is_not_positive(self) -> None:
        adjustments = _resolved(
            credits=[{"name": "c", "amount": "10"}],
            tax=[{"tax_type": "VAT", "rate": "0.2"}],
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10", eligible="10")

        records, _ = _compute(adjustments, accumulator)

        assert [record.category for record in records] == ["credit"]

    def test_tax_is_per_billing_entity(self) -> None:
        adjustments = _resolved(
            tax=[
                {"tax_type": "USSalesTax", "rate": "0.1"},
                {"tax_type": "VAT", "rate": "0.2", "billing_entity": MARKETPLACE_BILLING_ENTITY},
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="10")
        _charge(
            accumulator,
            account_id=PROD,
            product_code="listingcode",
            billing_entity=MARKETPLACE_BILLING_ENTITY,
            amount="50",
            eligible="0",
        )

        records, _ = _compute(adjustments, accumulator)

        assert {(record.tax_type, record.billing_entity, record.amount) for record in records} == {
            ("USSalesTax", AWS_BILLING_ENTITY, Decimal("1.000000")),
            ("VAT", MARKETPLACE_BILLING_ENTITY, Decimal("10.000000")),
        }

    def test_two_tax_entries_do_not_compound(self) -> None:
        adjustments = _resolved(
            tax=[
                {"tax_type": "State", "rate": "0.1"},
                {"tax_type": "County", "rate": "0.05"},
            ]
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, amount="100")

        records, _ = _compute(adjustments, accumulator)

        assert {(record.tax_type, record.amount) for record in records} == {
            ("State", Decimal("10.000000")),
            ("County", Decimal("5.000000")),
        }

    def test_tax_follows_the_account_filter(self) -> None:
        adjustments = _resolved(
            simulation={
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 48,
                "accounts": TWO_ACCOUNTS,
            },
            tax=[{"tax_type": "GST", "rate": "0.1", "account_ids": [STAGING]}],
        )
        accumulator = BaseCostAccumulator()
        _charge(accumulator, account_id=PROD, amount="10")

        assert _compute(adjustments, accumulator)[0] == []


# --------------------------------------------------------------------------- end to end


@pytest.fixture(scope="module")
def shipped_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The shipped teaching scenario, with every observer and both FOCUS versions."""
    output = tmp_path_factory.mktemp("billing_adjustments")
    return _run(
        load_scenario(str(SCENARIO_PATH)),
        output,
        focus_versions=["1.4", "1.5"],
    )


@pytest.fixture(scope="module")
def commitment_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A commitment-heavy run: an upfront RI fee, a Savings Plan and a large credit."""
    scenario = ScenarioConfig.model_validate(
        _raw(
            commitments=[
                {
                    "type": "reserved_instance",
                    "name": "ri",
                    "start_hour": 2,
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "count": 1,
                    "payment_option": "Partial Upfront",
                    "term": "1yr",
                    "discount_rate": "0.4",
                },
                {
                    "type": "savings_plan",
                    "name": "sp",
                    "offering_type": "ComputeSavingsPlans",
                    "hourly_commitment": "0.5",
                    "payment_option": "No Upfront",
                    "term": "1yr",
                    "discount_rate": "0.1",
                },
            ],
            credits=[{"name": "big", "amount": "10000"}],
            tax=[{"tax_type": "GST", "rate": "0.05"}],
            scripted_events=[
                {"hour": 0, "action": "launch_instances", "count": 3, "instance_type": "m5.large"}
            ],
        )
    )
    return _run(scenario, tmp_path_factory.mktemp("billing_adjustments_commitments"))


class TestCUR2:
    """The line items a bill-reading tool gets."""

    def test_every_category_is_billed(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT DISTINCT line_item_line_item_type FROM cur "
            "WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax') ORDER BY 1",
        )
        assert rows == [("Credit",), ("Refund",), ("Tax",)]

    def test_identity_and_bill_columns(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT line_item_line_item_type, bill_bill_type, bill_billing_entity, "
            "line_item_tax_type, round(line_item_unblended_cost, 6), "
            "round(line_item_blended_cost, 6), round(line_item_net_unblended_cost, 6), "
            "round(pricing_public_on_demand_cost, 6), line_item_usage_amount "
            "FROM cur WHERE line_item_line_item_type = 'Tax' AND BILLING_PERIOD = '2024-01' "
            "AND line_item_usage_account_id = '100000000002'",
        )
        assert rows == [
            ("Tax", "Anniversary", "AWS", "USSalesTax", 0.022336, 0.022336, 0.022336, 0.0, 1.0)
        ]

    def test_tax_type_is_set_only_on_tax_rows(self, shipped_run: Path) -> None:
        ((wrong,),) = _cur(
            shipped_run,
            "SELECT count(*) FROM cur WHERE line_item_line_item_type IN ('Credit', 'Refund') "
            "AND line_item_tax_type IS NOT NULL",
        )
        assert wrong == 0
        ((taxed,),) = _cur(
            shipped_run,
            "SELECT count(*) FROM cur WHERE line_item_line_item_type = 'Tax' "
            "AND line_item_tax_type IS NULL",
        )
        assert taxed == 0

    def test_refunds_carry_the_refund_bill_type_only(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT line_item_line_item_type, bill_bill_type FROM cur "
            "WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax') "
            "GROUP BY ALL ORDER BY 1",
        )
        assert rows == [
            ("Credit", "Anniversary"),
            ("Refund", "Refund"),
            ("Tax", "Anniversary"),
        ]

    def test_descriptions_name_the_adjustment(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT DISTINCT line_item_line_item_type, line_item_line_item_description "
            "FROM cur WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax') ORDER BY 1",
        )
        assert ("Credit", "prod-ec2-credit") in rows
        assert ("Credit", "staging-credit") in rows
        assert ("Refund", "goodwill-refund") in rows
        assert ("Tax", "USSalesTax on AWS charges") in rows
        assert ("Tax", "VAT on AWS Marketplace charges") in rows

    def test_charge_periods(self, shipped_run: Path) -> None:
        # Formatting in SQL keeps timestamps out of Python: older duckdb
        # releases cannot return TIMESTAMPTZ values without pytz.
        refund = _cur(
            shipped_run,
            "SELECT strftime(line_item_usage_start_date, '%Y-%m-%dT%H:%M:%S'), "
            "strftime(line_item_usage_end_date, '%Y-%m-%dT%H:%M:%S') FROM cur "
            "WHERE line_item_line_item_type = 'Refund'",
        )
        assert refund == [("2024-01-31T00:00:00", "2024-01-31T01:00:00")]
        credit = _cur(
            shipped_run,
            "SELECT DISTINCT strftime(line_item_usage_start_date, '%Y-%m-%dT%H:%M:%S'), "
            "strftime(line_item_usage_end_date, '%Y-%m-%dT%H:%M:%S') FROM cur "
            "WHERE line_item_line_item_type = 'Credit' ORDER BY 1",
        )
        # Credits and tax span the billing period clipped to the run.
        assert credit == [
            ("2024-01-30T06:00:00", "2024-02-01T00:00:00"),
            ("2024-02-01T00:00:00", "2024-02-03T06:00:00"),
        ]

    def test_identity_ids_stay_unique_across_the_run(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT BILLING_PERIOD, identity_line_item_id FROM cur "
            "ORDER BY BILLING_PERIOD, identity_line_item_id",
        )
        by_period: dict[str, list[str]] = {}
        for period, line_id in rows:
            by_period.setdefault(period, []).append(line_id)
        assert set(by_period) >= {"2024-01", "2024-02"}
        for period, ids in by_period.items():
            assert ids == [f"{period}-{ordinal:09d}" for ordinal in range(1, len(ids) + 1)]
        all_ids = [line_id for ids in by_period.values() for line_id in ids]
        assert len(set(all_ids)) == len(all_ids)
        ((period_rows,),) = _cur(
            shipped_run,
            "SELECT count(*) FROM cur WHERE line_item_line_item_type IN "
            "('Credit', 'Refund', 'Tax')",
        )
        assert period_rows > 0

    def test_a_credit_uses_up_its_balance_and_stops(self, shipped_run: Path) -> None:
        ((prod_credit,),) = _cur(
            shipped_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE line_item_line_item_description = 'prod-ec2-credit'",
        )
        assert prod_credit == -12.0

    def test_marketplace_tax_names_the_listing(self, shipped_run: Path) -> None:
        rows = _cur(
            shipped_run,
            "SELECT DISTINCT line_item_legal_entity, bill_billing_entity, "
            "product['product_name'], product['servicecode'] = line_item_product_code "
            "FROM cur WHERE line_item_tax_type = 'VAT'",
        )
        assert rows == [
            ("Acme Monitoring, Inc.", "AWS Marketplace", "Acme Observability Pro", True)
        ]


class TestFocus:
    """FOCUS carries the same three adjustments as charge categories."""

    def test_categories_frequency_and_null_columns(self, shipped_run: Path) -> None:
        rows = _focus(
            shipped_run,
            "SELECT ChargeCategory, ChargeFrequency, ChargeClass, "
            "PricingUnit, PricingQuantity, ConsumedQuantity, ConsumedUnit, "
            "ListUnitPrice, ContractedUnitPrice, SkuId, SkuMeter, SkuPriceId, "
            "SkuPriceDetails FROM focus "
            "WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax')",
        )
        assert rows
        for row in rows:
            category, frequency, charge_class = row[0], row[1], row[2]
            assert category in ("Credit", "Adjustment", "Tax")
            assert frequency == "One-Time"
            assert charge_class is None
            assert row[3:] == (None,) * 10

    def test_every_cost_metric_is_the_amount(self, shipped_run: Path) -> None:
        ((mismatched,),) = _focus(
            shipped_run,
            "SELECT count(*) FROM focus "
            "WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax') AND NOT ("
            "BilledCost = EffectiveCost AND BilledCost = ListCost "
            "AND BilledCost = ContractedCost "
            "AND BilledCost = PricingCurrencyEffectiveCost)",
        )
        assert mismatched == 0
        credit = _focus(
            shipped_run,
            "SELECT round(sum(BilledCost), 6) FROM focus WHERE ChargeCategory = 'Credit'",
        )
        assert float(credit[0][0]) == -13.0

    def test_service_identity_and_descriptions(self, shipped_run: Path) -> None:
        rows = _focus(
            shipped_run,
            "SELECT ChargeCategory, ServiceName, ServiceCategory, ChargeDescription "
            "FROM focus WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax') "
            "GROUP BY ALL ORDER BY 1, 4",
        )
        assert (
            "Tax",
            "Acme Observability Pro",
            "Other",
            "VAT on AWS Marketplace charges",
        ) in rows
        assert (
            "Credit",
            "Amazon Elastic Compute Cloud",
            "Compute",
            "prod-ec2-credit",
        ) in rows

    def test_both_versions_carry_the_same_adjustment_rows(self, shipped_run: Path) -> None:
        columns = (
            "ChargeCategory, ServiceName, ChargeDescription, "
            "strftime(ChargePeriodStart, '%Y-%m-%dT%H:%M:%S'), "
            "strftime(ChargePeriodEnd, '%Y-%m-%dT%H:%M:%S'), "
            "round(BilledCost, 6), round(EffectiveCost, 6), ChargeFrequency, ChargeClass"
        )
        for version in ("1.4", "1.5"):
            rows = _focus(
                shipped_run,
                f"SELECT {columns} FROM focus "
                "WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax') "
                "ORDER BY ChargeCategory, ChargeDescription, ChargePeriodStart, BilledCost",
                version=version,
            )
            assert len(rows) == 9, version
            if version == "1.4":
                first = rows
            else:
                assert rows == first

    def test_invoice_detail_ids_stay_unique(self, shipped_run: Path) -> None:
        ((total, distinct),) = _focus(
            shipped_run, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM focus"
        )
        assert total == distinct


class TestGroundTruth:
    """The answer key explains each adjustment without changing what checkpoints mean."""

    def test_records_carry_the_documented_fields(self, shipped_run: Path) -> None:
        records = _adjustment_records(shipped_run)
        assert {record["category"] for record in records} == {"credit", "refund", "tax"}
        for record in records:
            assert set(record) >= {
                "timestamp",
                "event_type",
                "category",
                "name",
                "period",
                "account_id",
                "product_code",
                "amount",
            }
            assert record["amount"] < 0 or record["category"] == "tax"

    def test_tax_records_name_their_type(self, shipped_run: Path) -> None:
        rows = {
            (record["tax_type"], record["billing_entity"])
            for record in _adjustment_records(shipped_run)
            if record["category"] == "tax"
        }
        assert rows == {
            ("USSalesTax", AWS_BILLING_ENTITY),
            ("VAT", MARKETPLACE_BILLING_ENTITY),
        }

    def test_checkpoints_keep_meaning_charges_before_adjustments(self, shipped_run: Path) -> None:
        """Checkpoints stay the hourly run rate of charges; adjustments are separate."""
        records = _ground_truth(shipped_run)
        checkpoints = [r for r in records if r["event_type"] == "hourly_checkpoint"]
        assert checkpoints
        # The last checkpoint closes the run's final hour. Its total is that
        # hour's charges, Marketplace included, with no credit, refund or tax
        # subtracted: those live in billing_adjustment records instead.
        ((last_hour,),) = _cur(
            shipped_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE line_item_line_item_type NOT IN ('Credit', 'Refund', 'Tax') "
            "AND line_item_usage_start_date = TIMESTAMPTZ '2024-02-03 05:00:00+00'",
        )
        assert float(last_hour) > 0
        last_checkpoint = max(checkpoints, key=lambda record: record["timestamp"])
        assert last_checkpoint["total_expected_cost"] == pytest.approx(
            float(last_hour), abs=TOLERANCE
        )


class TestReconciliation:
    """CUR 2.0, FOCUS and ground truth must agree on the money."""

    def test_shipped_scenario_reconciles(self, shipped_run: Path) -> None:
        cur = _cur_totals(shipped_run)
        focus = _focus_totals(shipped_run)
        gt = _gt_totals(shipped_run)
        for category in ("credit", "refund", "tax"):
            cur_total = cur.get(CUR_TYPES[category], 0.0)
            focus_total = focus.get(FOCUS_CATEGORIES[category], 0.0)
            assert cur_total == pytest.approx(gt[category], abs=TOLERANCE)
            assert focus_total == pytest.approx(gt[category], abs=TOLERANCE)

    def test_commitments_net_correctly(self, commitment_run: Path) -> None:
        cur = _cur_totals(commitment_run)
        focus = _focus_totals(commitment_run)
        gt = _gt_totals(commitment_run)
        for category in ("credit", "refund", "tax"):
            cur_total = cur.get(CUR_TYPES[category], 0.0)
            focus_total = focus.get(FOCUS_CATEGORIES[category], 0.0)
            assert cur_total == pytest.approx(gt[category], abs=TOLERANCE)
            assert focus_total == pytest.approx(gt[category], abs=TOLERANCE)

    def test_an_upfront_fee_is_billed_but_never_credited(self, commitment_run: Path) -> None:
        cur = _cur_totals(commitment_run)
        ((upfront,),) = _cur(
            commitment_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE line_item_line_item_type = 'Fee'",
        )
        assert upfront > 0
        eligible = (
            cur.get("Usage", 0.0)
            + cur.get("DiscountedUsage", 0.0)
            + cur.get("SavingsPlanCoveredUsage", 0.0)
            + cur.get("SavingsPlanNegation", 0.0)
            + cur.get("RIFee", 0.0)
            + cur.get("SavingsPlanRecurringFee", 0.0)
        )
        assert cur["Credit"] == pytest.approx(-eligible, abs=TOLERANCE)
        # Tax is charged on the net base, and that base includes the upfront fee.
        ((net_base,),) = _cur(
            commitment_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE line_item_line_item_type NOT IN ('Tax', 'Credit', 'Refund')",
        )
        assert cur["Tax"] == pytest.approx(0.05 * (net_base + cur["Credit"]), abs=1e-4)

    def test_savings_plan_negations_net_to_zero(self, commitment_run: Path) -> None:
        ((net,),) = _cur(
            commitment_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur WHERE "
            "line_item_line_item_type IN ('SavingsPlanCoveredUsage', 'SavingsPlanNegation')",
        )
        assert net == 0.0


class TestCLISummary:
    """The completion summary reports net spend and charges-only service ranks."""

    def test_spend_is_net_and_top_services_ignore_adjustments(self, shipped_run: Path) -> None:
        from curgen.cli import summarize_spend

        spend = summarize_spend(shipped_run)
        assert spend is not None
        ((net,),) = _cur(shipped_run, "SELECT round(sum(line_item_unblended_cost), 6) FROM cur")
        assert spend["total"] == pytest.approx(float(net), abs=TOLERANCE)
        ((ec2_charges,),) = _cur(
            shipped_run,
            "SELECT round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE line_item_line_item_type NOT IN ('Credit', 'Refund', 'Tax') "
            "AND coalesce(product_servicecode, line_item_product_code) = 'AmazonEC2'",
        )
        assert dict(spend["top"])["AmazonEC2"] == pytest.approx(float(ec2_charges), abs=TOLERANCE)


class TestFidelity:
    """Adjustment rows must not depend on CUR aggregation or FOCUS granularity."""

    @staticmethod
    def _adjustment_totals(root: Path) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        cur = _cur(
            root,
            "SELECT BILLING_PERIOD, line_item_line_item_type, line_item_usage_account_id, "
            "line_item_product_code, round(line_item_unblended_cost, 6) FROM cur "
            "WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax') "
            "ORDER BY 1, 2, 3, 4",
        )
        focus = _focus(
            root,
            "SELECT strftime(BillingPeriodStart, '%Y-%m'), ChargeCategory, SubAccountId, "
            "round(BilledCost, 6)::DOUBLE FROM focus "
            "WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax') "
            "ORDER BY 1, 2, 3, 4",
        )
        return cur, focus

    def test_aggregated_cur_and_daily_focus_match_hourly(
        self, shipped_run: Path, tmp_path: Path
    ) -> None:
        scenario = load_scenario(str(SCENARIO_PATH))
        scenario.output.cur.aggregation_enabled = True
        scenario.output.cur.hourly_window_days = 1
        scenario.output.focus_granularity = "daily"
        output = _run(scenario, tmp_path)

        hourly_cur, hourly_focus = self._adjustment_totals(shipped_run)
        rolled_cur, rolled_focus = self._adjustment_totals(output)
        assert rolled_cur == hourly_cur
        assert rolled_focus == hourly_focus

    def test_daily_focus_rows_pass_through_unchanged(
        self, shipped_run: Path, tmp_path: Path
    ) -> None:
        scenario = load_scenario(str(SCENARIO_PATH))
        scenario.output.focus_granularity = "daily"
        output = _run(scenario, tmp_path)
        columns = (
            "ChargeCategory, ServiceName, ChargeDescription, ChargeFrequency, "
            "strftime(ChargePeriodStart, '%Y-%m-%dT%H:%M:%S'), "
            "strftime(ChargePeriodEnd, '%Y-%m-%dT%H:%M:%S'), "
            "round(BilledCost, 6)::DOUBLE"
        )
        daily = _focus(
            output,
            f"SELECT {columns} FROM focus WHERE ChargeCategory IN "
            "('Credit', 'Adjustment', 'Tax') ORDER BY 2, 3, 5",
        )
        hourly = _focus(
            shipped_run,
            f"SELECT {columns} FROM focus WHERE ChargeCategory IN "
            "('Credit', 'Adjustment', 'Tax') ORDER BY 2, 3, 5",
        )
        assert daily == hourly


# --------------------------------------------------------------------------- discounts


#: A discount that exercises the interaction: a default rate, one service carved
#: out entirely, and Marketplace opted in. The carve-out is what makes the
#: per-service lookup observable -- EBS volume rows must bill at list while
#: everything else takes the default rate.
DISCOUNT = {
    "type": "edp",
    "percent": 10,
    "services": {"ebs": 0},
    "include_marketplace": True,
}

MARKETPLACE_SUBSCRIPTIONS = [
    {
        "name": "obs",
        "product_name": "Acme Observability Pro",
        "seller": "Acme Monitoring, Inc.",
        "hourly_fee": "0.5",
    }
]

#: Commitments whose fees are upfront cash: an RI ``Fee`` and a Savings Plan
#: ``SavingsPlanUpfrontFee``. Both are billed, both are discounted, and neither
#: is credit-eligible, which is the interaction's sharpest edge.
UPFRONT_COMMITMENTS = [
    {
        "type": "reserved_instance",
        "name": "ri",
        "start_hour": 2,
        "region": "us-east-1",
        "instance_type": "m5.large",
        "count": 1,
        "payment_option": "Partial Upfront",
        "term": "1yr",
        "discount_rate": "0.4",
    },
    {
        "type": "savings_plan",
        "name": "sp",
        "offering_type": "ComputeSavingsPlans",
        "hourly_commitment": "0.5",
        "payment_option": "All Upfront",
        "term": "1yr",
        "discount_rate": "0.1",
    },
]

#: One tax entry per billing entity, so both bases are exercised.
DISCOUNT_TAXES = [
    {"tax_type": "USSalesTax", "rate": "0.08"},
    {"tax_type": "VAT", "rate": "0.2", "billing_entity": "AWS Marketplace"},
]

#: CUR adjustment type -> the FOCUS charge category it renders as. Every
#: comparison below is keyed on the FOCUS spelling.
_CUR_CATEGORY = {"Credit": "Credit", "Refund": "Adjustment", "Tax": "Tax"}
_GT_CATEGORY = {"credit": "Credit", "refund": "Adjustment", "tax": "Tax"}

#: The line-item types whose charges a credit may draw on.
CREDITABLE_TYPES = (
    "Usage",
    "DiscountedUsage",
    "RIFee",
    "SavingsPlanRecurringFee",
)


def _discounted_scenario(*, with_commitments: bool, credit: str = "5.00") -> ScenarioConfig:
    """A run with a discount, a credit, a refund and one tax entry per entity.

    It spans a calendar-month boundary (Jan 30 to Feb 2) so the per-period
    figures are exercised, and the Marketplace subscription covers every hour of
    it so the ``include_marketplace`` opt-in is exercised too.

    Args:
        with_commitments: Whether to bill an upfront RI fee and an upfront
            Savings Plan fee as well.
        credit: The credit's balance. A large one is fully consumed, which pins
            the credit-eligible base exactly.

    Returns:
        The validated scenario.
    """
    return ScenarioConfig.model_validate(
        _raw(
            simulation=_simulation("2024-01-30T00:00:00", 96),
            discount=DISCOUNT,
            marketplace_subscriptions=MARKETPLACE_SUBSCRIPTIONS,
            commitments=UPFRONT_COMMITMENTS if with_commitments else [],
            credits=[{"name": "welcome", "amount": credit}],
            refunds=[
                {
                    "name": "goodwill",
                    "amount": "0.40",
                    "date": "2024-01-31",
                    "account_id": PROD,
                    "product_code": "AmazonEC2",
                }
            ],
            tax=DISCOUNT_TAXES,
            scripted_events=[
                {"hour": 0, "action": "launch_instances", "count": 3, "instance_type": "m5.large"},
                {
                    "hour": 4,
                    "action": "create_volumes",
                    "count": 2,
                    "size_gb": 100,
                    "volume_type": "gp3",
                },
            ],
        )
    )


def _marketplace_names() -> dict[str, str]:
    """Marketplace product code -> the listing name FOCUS renders as ``ServiceName``."""
    return {
        subscription.product_code: subscription.product_name
        for subscription in resolve_marketplace_subscriptions(
            _discounted_scenario(with_commitments=False)
        )
    }


def _cur_adjustments(root: Path) -> set[tuple[str, str, str, str, float]]:
    """CUR adjustment rows as ``(period, category, account, product, amount)``."""
    rows = _cur(
        root,
        "SELECT BILLING_PERIOD, line_item_line_item_type, line_item_usage_account_id, "
        "line_item_product_code, round(sum(line_item_unblended_cost), 6)::DOUBLE FROM cur "
        "WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax') GROUP BY 1, 2, 3, 4",
    )
    return {
        (f"{period}-01", _CUR_CATEGORY[str(name)], str(account), str(product), float(amount))
        for period, name, account, product, amount in rows
    }


def _focus_adjustments(root: Path) -> set[tuple[str, str, str, str, float]]:
    """FOCUS adjustment rows, with ``ServiceName`` mapped back to a product code.

    FOCUS carries a service display name where CUR 2.0 carries a product code,
    and a Marketplace adjustment keeps the listing's name, so the mapping is
    built from the listing names the scenario declares.
    """
    listings = _marketplace_names()
    # Every product code the run bills under, so the lookup covers whatever
    # services (or commitment fees) this scenario happens to produce.
    codes = {
        str(row[0])
        for row in _cur(root, "SELECT DISTINCT line_item_product_code FROM cur")
        if row[0] is not None
    }
    by_name: dict[str, str] = {name: code for code, name in listings.items()}
    for code in codes:
        by_name.setdefault(listings.get(code, focus_service_info(code).name), code)
    rows = _focus(
        root,
        "SELECT strftime(BillingPeriodStart, '%Y-%m'), ChargeCategory, SubAccountId, "
        "ServiceName, round(sum(BilledCost), 6)::DOUBLE FROM focus "
        "WHERE ChargeCategory IN ('Credit', 'Adjustment', 'Tax') GROUP BY 1, 2, 3, 4",
    )
    return {
        (f"{period}-01", str(category), str(account), by_name[str(service)], float(amount))
        for period, category, account, service, amount in rows
    }


def _gt_adjustments(root: Path) -> set[tuple[str, str, str, str, float]]:
    """Ground-truth adjustment records in the same shape the CUR rows take."""
    return {
        (
            str(record["period"]),
            _GT_CATEGORY[str(record["category"])],
            str(record["account_id"]),
            str(record["product_code"]),
            round(float(record["amount"]), 6),
        )
        for record in _adjustment_records(root)
    }


def _non_marketplace_charges(root: Path, columns: str) -> list[tuple[Any, ...]]:
    """Sum ``columns`` over the charge rows a credit may draw on, AWS entity only."""
    return _cur(
        root,
        f"SELECT {columns} FROM cur WHERE line_item_line_item_type IN "
        f"({', '.join(repr(name) for name in CREDITABLE_TYPES)}) "
        "AND bill_billing_entity = 'AWS'",
    )


@pytest.fixture(scope="module")
def discounted_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """The discount scenario at both granularities, with and without commitments."""
    runs: dict[str, Path] = {}
    for label, with_commitments in (("plain", False), ("commitments", True)):
        runs[label] = _run(
            _discounted_scenario(with_commitments=with_commitments),
            tmp_path_factory.mktemp(f"discount_{label}"),
        )
        rolled = _discounted_scenario(with_commitments=with_commitments)
        rolled.output.cur.aggregation_enabled = True
        rolled.output.cur.hourly_window_days = 1
        rolled.output.focus_granularity = "daily"
        runs[f"{label}_rolled"] = _run(rolled, tmp_path_factory.mktemp(f"discount_{label}_rolled"))
    return runs


class TestDiscounts:
    """A declared discount and declared adjustments must compose, and agree."""

    @pytest.mark.parametrize("label", ["plain", "commitments"])
    def test_every_renderer_agrees_per_period_account_and_product(
        self, discounted_runs: dict[str, Path], label: str
    ) -> None:
        root = discounted_runs[label]
        cur = _cur_adjustments(root)
        assert cur, "the scenario must bill every adjustment category"
        assert _focus_adjustments(root) == cur
        assert _gt_adjustments(root) == cur
        # Two periods, all three categories, so the comparison really is per
        # period and per product rather than one netted total.
        assert {row[0] for row in cur} == {"2024-01-01", "2024-02-01"}
        assert {row[1] for row in cur} == {"Credit", "Adjustment", "Tax"}

    @pytest.mark.parametrize("label", ["plain", "commitments"])
    def test_daily_and_aggregated_granularities_match_hourly(
        self, discounted_runs: dict[str, Path], label: str
    ) -> None:
        rolled = discounted_runs[f"{label}_rolled"]
        assert _cur_adjustments(rolled) == _cur_adjustments(discounted_runs[label])
        assert _focus_adjustments(rolled) == _focus_adjustments(discounted_runs[label])
        assert _gt_adjustments(rolled) == _gt_adjustments(discounted_runs[label])

    @pytest.mark.parametrize("label", ["plain", "commitments"])
    def test_tax_is_the_rate_times_the_after_discount_net_base(
        self, discounted_runs: dict[str, Path], label: str
    ) -> None:
        root = discounted_runs[label]
        # Every charge row's net columns hold the after-discount amount, and a
        # discount line item's net is 0, so this sum is gross minus discount.
        net = {
            (f"{period}-01", str(account), str(product), str(entity)): float(amount)
            for period, account, product, entity, amount in _cur(
                root,
                "SELECT BILLING_PERIOD, line_item_usage_account_id, line_item_product_code, "
                "bill_billing_entity, round(sum(line_item_net_unblended_cost), 6)::DOUBLE "
                "FROM cur WHERE line_item_line_item_type NOT IN ('Credit', 'Refund', 'Tax') "
                "GROUP BY 1, 2, 3, 4",
            )
        }
        offsets: dict[tuple[str, str, str], float] = {}
        for period, category, account, product, amount in _cur_adjustments(root):
            if category == "Tax":
                continue
            offsets[(period, account, product)] = (
                offsets.get((period, account, product), 0.0) + amount
            )
        taxes = _cur(
            root,
            "SELECT BILLING_PERIOD, bill_billing_entity, line_item_tax_type, "
            "line_item_usage_account_id, line_item_product_code, "
            "round(sum(line_item_unblended_cost), 6)::DOUBLE FROM cur "
            "WHERE line_item_line_item_type = 'Tax' GROUP BY 1, 2, 3, 4, 5",
        )
        # A base at or below zero bills no tax row, so the entities are pinned
        # rather than the row count.
        assert {str(row[1]) for row in taxes} == {AWS_BILLING_ENTITY, "AWS Marketplace"}
        rates = {"USSalesTax": 0.08, "VAT": 0.2}
        for period, entity, tax_type, account, product, amount in taxes:
            month = f"{period}-01"
            base = net[(month, str(account), str(product), str(entity))]
            if entity == AWS_BILLING_ENTITY:
                # Credits and refunds reduce the AWS base, never Marketplace's.
                base += offsets.get((month, str(account), str(product)), 0.0)
            assert float(amount) == pytest.approx(rates[str(tax_type)] * base, abs=1e-5)

    @pytest.mark.parametrize("label", ["plain", "commitments"])
    def test_credit_never_exceeds_the_after_discount_eligible_cost(
        self, discounted_runs: dict[str, Path], label: str
    ) -> None:
        root = discounted_runs[label]
        credit = _cur_totals(root)["Credit"]
        assert credit < 0  # the declared balance was applied
        ((gross,),) = _non_marketplace_charges(
            root, "round(sum(line_item_unblended_cost), 6)::DOUBLE"
        )
        ((net,),) = _non_marketplace_charges(
            root, "round(sum(line_item_net_unblended_cost), 6)::DOUBLE"
        )
        # The discount really does lower what a credit may draw on...
        assert net < gross
        # ...and the credit never exceeds it.
        assert -credit <= net + TOLERANCE

    def test_a_large_credit_stops_at_the_after_discount_eligible_cost(self, tmp_path: Path) -> None:
        """A credit big enough to clear the base stops at the after-discount cost.

        This is the assertion that pins the upfront-fee exemption: a fee's own
        discount must not appear in the credit base, so the credit is exactly the
        after-discount usage and recurring-fee cost and no more.
        """
        root = _run(_discounted_scenario(with_commitments=True, credit="10000.00"), tmp_path)
        credit = _cur_totals(root)["Credit"]
        ((net,),) = _non_marketplace_charges(
            root, "round(sum(line_item_net_unblended_cost), 6)::DOUBLE"
        )
        # The rows are rounded to six decimals one bucket at a time and the
        # credit records to six decimals again, so the two sums can differ by a
        # couple of micro-dollars without either being wrong.
        assert credit == pytest.approx(-net, abs=1e-5)

    def test_per_service_override_and_marketplace_opt_in_are_applied(
        self, discounted_runs: dict[str, Path]
    ) -> None:
        root = discounted_runs["plain"]
        rows = dict(
            _cur(
                root,
                "SELECT line_item_line_item_type, round(sum(line_item_unblended_cost), 6)::DOUBLE "
                "FROM cur WHERE bill_billing_entity = 'AWS' GROUP BY 1",
            )
        )
        assert rows["EdpDiscount"] < 0
        # EBS is carved out at 0%, so no EBS row is discounted at all.
        ((ebs_rows, ebs_discounted),) = _cur(
            root,
            "SELECT count(*), count(*) FILTER (WHERE discount_total_discount IS NOT NULL) "
            "FROM cur WHERE line_item_usage_type LIKE 'EBS:%'",
        )
        assert ebs_rows > 0
        assert ebs_discounted == 0
        # Marketplace is opted in, so its rows carry a discount too.
        ((marketplace_discounted,),) = _cur(
            root,
            "SELECT count(*) FROM cur WHERE bill_billing_entity = 'AWS Marketplace' "
            "AND discount_total_discount IS NOT NULL",
        )
        assert marketplace_discounted > 0

    def test_adjustment_rows_are_never_discounted(self, discounted_runs: dict[str, Path]) -> None:
        root = discounted_runs["commitments"]
        rows = _cur(
            root,
            "SELECT count(*), "
            "count(*) FILTER (WHERE discount_total_discount IS NOT NULL), "
            "count(*) FILTER (WHERE discount IS NOT NULL), "
            "count(*) FILTER (WHERE line_item_net_unblended_cost <> line_item_unblended_cost) "
            "FROM cur WHERE line_item_line_item_type IN ('Credit', 'Refund', 'Tax')",
        )
        assert len(rows) == 1
        total, discounted, discounted_map, net_differs = rows[0]
        assert total > 0
        assert (discounted, discounted_map, net_differs) == (0, 0, 0)


# --------------------------------------------------------------------------- invariants


class TestDeterminism:
    def test_two_runs_are_byte_identical(self, tmp_path: Path) -> None:
        scenario = load_scenario(str(SCENARIO_PATH))
        first = _run(scenario, tmp_path / "first")
        second = _run(scenario, tmp_path / "second")

        first_files = sorted(cur2_parquet_files(first))
        second_files = sorted(cur2_parquet_files(second))
        assert [p.name for p in first_files] == [p.name for p in second_files]
        for left, right in zip(first_files, second_files, strict=True):
            assert left.read_bytes() == right.read_bytes()

        first_gt = {
            path.name: path.read_text() for path in sorted((first / "ground_truth").glob("*.jsonl"))
        }
        second_gt = {
            path.name: path.read_text()
            for path in sorted((second / "ground_truth").glob("*.jsonl"))
        }
        assert first_gt == second_gt


class TestNoAdjustments:
    """The untouched fast path: no lists, no rows, no records, no byte change."""

    def test_absent_and_empty_lists_are_identical(self, tmp_path: Path) -> None:
        base = {
            "scripted_events": [
                {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "m5.large"}
            ],
            "marketplace_subscriptions": [
                {
                    "name": "obs",
                    "product_name": "Acme Observability Pro",
                    "seller": "Acme Monitoring, Inc.",
                    "hourly_fee": "0.5",
                }
            ],
        }
        absent = _run(ScenarioConfig.model_validate(_raw(**base)), tmp_path / "absent")
        empty = _run(
            ScenarioConfig.model_validate(_raw(**base, credits=[], refunds=[], tax=[])),
            tmp_path / "empty",
        )

        assert _cur(
            absent,
            "SELECT count(*) FROM cur WHERE line_item_line_item_type IN "
            "('Credit', 'Refund', 'Tax')",
        ) == [(0,)]
        assert _adjustment_records(absent) == []
        focus_files = focus_parquet_files(absent)
        assert focus_files

        for left, right in zip(
            sorted(cur2_parquet_files(absent)), sorted(cur2_parquet_files(empty)), strict=True
        ):
            assert left.read_bytes() == right.read_bytes()
        absent_gt = {
            path.name: path.read_bytes()
            for path in sorted((absent / "ground_truth").glob("*.jsonl"))
        }
        empty_gt = {
            path.name: path.read_bytes()
            for path in sorted((empty / "ground_truth").glob("*.jsonl"))
        }
        assert absent_gt == empty_gt


class TestRunStart:
    TAX = [{"tax_type": "VAT", "rate": "0.2"}]

    def test_adjustments_need_a_start_on_the_hour(self) -> None:
        with pytest.raises(ValidationError, match="on the hour"):
            _config(simulation=_simulation("2024-01-01T06:30:00"), tax=self.TAX)

    def test_a_run_without_adjustments_may_start_off_the_hour(self) -> None:
        _config(simulation=_simulation("2024-01-01T06:30:00"))

    def test_a_refund_on_the_first_day_of_a_mid_day_run_bills_from_the_start(self) -> None:
        refund = {
            "name": "r",
            "amount": "1",
            "date": "2024-01-01",
            "account_id": PROD,
            "product_code": "AmazonEC2",
        }
        resolved = _resolved(simulation=_simulation("2024-01-01T06:00:00"), refunds=[refund])
        assert resolved.refunds[0].at == datetime(2024, 1, 1, 6, tzinfo=UTC)

    def test_a_mid_day_start_taxes_a_monthly_fee_alike_in_all_outputs(self, tmp_path: Path) -> None:
        scenario = _config(
            simulation=_simulation("2024-01-30T06:00:00", 96),
            marketplace_subscriptions=[
                {
                    "name": "monitoring",
                    "product_name": "Monitoring",
                    "seller": "Acme",
                    "account_id": PROD,
                    "monthly_fee": 100,
                }
            ],
            tax=[{"tax_type": "VAT", "rate": "0.2", "billing_entity": "AWS Marketplace"}],
        )
        root = _run(scenario, tmp_path)

        expected = _cur_totals(root)["Tax"]
        assert expected > 0
        assert sum(r["amount"] for r in _adjustment_records(root)) == pytest.approx(expected)


class TestFocusReadme:
    @pytest.mark.parametrize("has_commitments", [False, True])
    @pytest.mark.parametrize("has_discount", [False, True])
    def test_the_caveat_never_calls_adjustments_out_of_scope(
        self, has_commitments: bool, has_discount: bool, tmp_path: Path
    ) -> None:
        path = write_focus_thinness_readme(
            tmp_path,
            ["1.5"],
            has_commitments=has_commitments,
            has_discount=has_discount,
            has_adjustments=True,
        )
        text = " ".join(path.read_text(encoding="utf-8").split())

        for stale in ("refunds, taxes", "on every row in this", "so no `Credit` row"):
            assert stale not in text
