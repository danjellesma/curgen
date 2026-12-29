"""Convertible Reserved Instance exchanges: the quote, and what each output says about it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.commitments.exchange import ExchangeTarget, ReservationExchangeError, quote_exchange
from curgen.commitments.models import (
    CommitmentLedger,
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    RIOfferingClass,
    RIScope,
)
from curgen.commitments.pricing import CommitmentRates
from tests.bill_run_helpers import (
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
    teaching_scenario,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
YEAR = 8760

#: (upfront fee, hourly fee) per instance type and payment option, easy to divide by a year.
PRICES = {
    ("m5.large", PaymentOption.PARTIAL_UPFRONT): ("876", "0.10"),
    ("m5.large", PaymentOption.NO_UPFRONT): ("0", "0.20"),
    ("c5.large", PaymentOption.PARTIAL_UPFRONT): ("1314", "0.15"),
    ("c5.large", PaymentOption.ALL_UPFRONT): ("2628", "0"),
    ("t3.nano", PaymentOption.PARTIAL_UPFRONT): ("8.76", "0.001"),
}


def rates_for(ri: ReservedInstanceCommitment) -> CommitmentRates | None:
    price = PRICES.get((ri.instance_type, ri.payment_option))
    if price is None:
        return None
    upfront, hourly = (Decimal(value) for value in price)
    return CommitmentRates(
        od_rate=Decimal(1),
        effective_rate=upfront / YEAR + hourly,
        hourly_upfront_amortization=upfront / YEAR,
        hourly_recurring_fee=hourly,
        total_upfront=upfront,
        discount_pct=Decimal(0),
    )


def held(commitment_id: str = "ri-old", **fields: Any) -> ReservedInstanceCommitment:
    values: dict[str, Any] = {
        "commitment_id": commitment_id,
        "arn": f"arn:{commitment_id}",
        "subscription_id": "1",
        "owner_account_id": "111111111111",
        "service": "ec2",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "offering_class": RIOfferingClass.CONVERTIBLE,
        "payment_option": PaymentOption.PARTIAL_UPFRONT,
        "count": 1,
        "start_time": T0,
        "end_time": T0 + YEAR * HOUR,
        **fields,
    }
    return ReservedInstanceCommitment(**values)


def exchange(
    *sources: ReservedInstanceCommitment, at: int = YEAR // 2, **target: Any
) -> ReservedInstanceCommitment:
    return quote_exchange(
        sources,
        ExchangeTarget(**target),
        commitment_id="ri-new",
        arn="arn:ri-new",
        subscription_id="2",
        name=None,
        tags={},
        timestamp=T0 + at * HOUR,
        rates_for=rates_for,
    )


# --- the quote ----------------------------------------------------------------------------


def test_count_is_the_value_ratio_rounded_up_and_the_true_up_is_the_upfront_gap() -> None:
    """Halfway through: 2 x (438 + 438) = 1752 buys 2 at 657 + 657 = 1314, for 438 more."""
    new = exchange(held(count=2), instance_type="c5.large")
    assert new.count == 2
    assert new.exchange is not None
    assert new.exchange.source_value == 1752
    assert new.exchange.source_upfront_value == 876
    assert new.exchange.target_value == 2628
    assert new.exchange.target_upfront_value == 1314
    assert new.exchange.true_up == 438


def test_an_exact_ratio_is_not_rounded_up() -> None:
    assert exchange(held(count=3), instance_type="c5.large").count == 2
    # A third of a year does not divide evenly; the two sides still match.
    assert exchange(held(count=3), instance_type="c5.large", at=YEAR // 3 + 1).count == 2


def test_no_true_up_when_the_old_upfront_value_covers_the_new() -> None:
    new = exchange(held(count=3), instance_type="c5.large")
    assert new.exchange is not None
    assert new.exchange.true_up == 0


def test_at_least_one_reservation_comes_back() -> None:
    assert exchange(held(instance_type="t3.nano"), instance_type="c5.large").count == 1


def test_the_new_reservation_keeps_the_term_and_its_end() -> None:
    old = held(count=2, tenancy="Dedicated", sharing_enabled=False)
    new = exchange(old, instance_type="c5.large")
    assert (new.start_time, new.end_time) == (T0 + YEAR // 2 * HOUR, old.end_time)
    assert (new.term, new.payment_option) == (old.term, old.payment_option)
    assert (new.tenancy, new.sharing_enabled) == ("Dedicated", False)
    assert new.offering_class is RIOfferingClass.CONVERTIBLE
    assert new.lease_hours == YEAR // 2


def test_a_merge_takes_the_longest_term_and_the_latest_end() -> None:
    later = T0 + 2 * YEAR * HOUR
    new = exchange(held("a"), held("b", term=CommitmentTerm.THREE_YEAR, end_time=later))
    assert (new.term, new.end_time) == (CommitmentTerm.THREE_YEAR, later)
    assert new.exchange is not None
    assert new.exchange.source_commitment_ids == ("a", "b")
    # 876 left on the first and three times that on the second, over 1.5 years.
    assert new.exchange.source_value == 876 * 4
    assert new.count == 2


def test_scope_follows_the_zone() -> None:
    zonal = exchange(held(), availability_zone="us-east-1a")
    assert (zonal.scope, zonal.availability_zone) == (RIScope.AVAILABILITY_ZONE, "us-east-1a")
    old = held(scope=RIScope.AVAILABILITY_ZONE, availability_zone="us-east-1b")
    assert exchange(old, instance_type="c5.large").availability_zone == "us-east-1b"
    assert exchange(old, scope=RIScope.REGION).availability_zone is None


@pytest.mark.parametrize(
    ("old", "requested", "result"),
    [
        (PaymentOption.NO_UPFRONT, None, PaymentOption.NO_UPFRONT),
        (PaymentOption.NO_UPFRONT, PaymentOption.PARTIAL_UPFRONT, PaymentOption.PARTIAL_UPFRONT),
        (PaymentOption.PARTIAL_UPFRONT, PaymentOption.ALL_UPFRONT, PaymentOption.ALL_UPFRONT),
    ],
)
def test_payment_option(
    old: PaymentOption, requested: PaymentOption | None, result: PaymentOption
) -> None:
    source = held(payment_option=old)
    kind = "m5.large" if requested is not PaymentOption.ALL_UPFRONT else "c5.large"
    if requested is None:
        assert exchange(source, availability_zone="us-east-1a").payment_option is result
    else:
        assert exchange(source, instance_type=kind, payment_option=requested).payment_option is (
            result
        )


@pytest.mark.parametrize(
    ("sources", "target", "reason"),
    [
        ([], {}, "no reservation"),
        ([held(), held()], {}, "named twice"),
        ([held(offering_class="standard")], {"instance_type": "c5.large"}, "standard"),
        ([held(service="rds", engine="mysql")], {"instance_type": "c5.large"}, "only ec2"),
        ([held(end_time=T0 + HOUR)], {"instance_type": "c5.large"}, "not active"),
        (
            [held(end_time=T0 + (YEAR // 2 + 23) * HOUR)],
            {"instance_type": "c5.large"},
            "24 hours",
        ),
        ([held("a"), held("b", region="us-west-2")], {}, "regions"),
        ([held("a"), held("b", owner_account_id="222222222222")], {}, "owner"),
        ([held()], {"payment_option": PaymentOption.NO_UPFRONT}, "No Upfront"),
        ([held()], {}, "does not change"),
        ([held()], {"instance_type": "x9.large"}, "no convertible 1yr"),
        ([held(instance_type="x9.large")], {"instance_type": "c5.large"}, "to value it"),
        ([held()], {"scope": RIScope.AVAILABILITY_ZONE}, "is required"),
        (
            [held()],
            {"scope": RIScope.REGION, "availability_zone": "us-east-1a"},
            "only valid",
        ),
    ],
)
def test_refused_exchanges(
    sources: list[ReservedInstanceCommitment], target: dict[str, Any], reason: str
) -> None:
    with pytest.raises(ReservationExchangeError, match=reason):
        exchange(*sources, **target)


def test_the_ledger_ends_what_was_given_up_when_the_new_one_starts() -> None:
    ledger = CommitmentLedger()
    ledger.add(held())
    new = exchange(held(), instance_type="c5.large")
    ledger.exchange(new)
    old = ledger.find("ri-old")
    assert isinstance(old, ReservedInstanceCommitment)
    assert (old.end_time, old.exchanged_for) == (new.start_time, "ri-new")
    assert [ri.commitment_id for ri in ledger.active_ris_at(new.start_time)] == ["ri-new"]
    assert [ri.commitment_id for ri in ledger.active_ris_at(new.start_time - HOUR)] == ["ri-old"]
    with pytest.raises(ValueError, match="did not come from an exchange"):
        ledger.exchange(held("other"))
    with pytest.raises(ValueError, match="unknown reservation"):
        CommitmentLedger().exchange(new)


def test_a_reused_name_finds_the_active_reservation() -> None:
    ledger = CommitmentLedger()
    ledger.add(held("a", name="web", end_time=T0 + HOUR))
    ledger.add(held("b", name="web", start_time=T0 + HOUR))
    for hour, expected in ((0, "a"), (1, "b")):
        found = ledger.find("web", at=T0 + hour * HOUR)
        assert found is not None
        assert found.commitment_id == expected


# --- whole runs ---------------------------------------------------------------------------

DISCOUNT = {"type": "edp", "percent": 10}


@pytest.fixture(scope="module", params=["hourly", "daily"])
def teaching_run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> BillRun:
    config = teaching_scenario("convertible_exchange")
    if request.param == "daily":
        config["output"] = {"cur": {"granularity": "daily"}, "focus_granularity": "daily"}
    return run_bill(config, tmp_path_factory.mktemp("exchange"))


def _fees(run: BillRun, line_item_type: str) -> list[dict[str, Any]]:
    return sorted(
        (row for row in run.cur if row["line_item_line_item_type"] == line_item_type),
        key=lambda row: (row["line_item_usage_start_date"], row["reservation_reservation_a_r_n"]),
    )


def _exchanges(run: BillRun) -> list[dict[str, Any]]:
    return [record for record in run.truth if record["event_type"] == "commitment_exchange"]


def test_bill_focus_and_ground_truth_agree(tmp_path: Path) -> None:
    run = run_bill(teaching_scenario("convertible_exchange"), tmp_path)
    assert_outputs_agree(run)
    assert_deltas_add_up(run)
    assert run.warnings() == []


def test_the_true_up_is_the_only_upfront_charge(teaching_run: BillRun) -> None:
    first, second = _fees(teaching_run, "Fee")
    records = _exchanges(teaching_run)
    assert [record["true_up"] for record in records] == pytest.approx(
        [first["line_item_unblended_cost"], second["line_item_unblended_cost"]]
    )
    remaining = 7992 / 8760
    assert first["line_item_unblended_cost"] == pytest.approx((3 * 514 - 4 * 294) * remaining)
    assert first["reservation_upfront_value"] == pytest.approx(3 * 514 * remaining)
    assert first["reservation_number_of_reservations"] == "3"
    assert first["reservation_units_per_reservation"] == "7992"
    assert first["bill_bill_type"] == "Purchase"
    assert first["line_item_usage_end_date"] == datetime(2024, 12, 30)
    one_time = [row for row in teaching_run.focus if row["ChargeFrequency"] == "One-Time"]
    assert sorted(float(row["BilledCost"]) for row in one_time) == pytest.approx(
        sorted(record["true_up"] for record in records)
    )
    # 3 x c5.xlarge is 24 normalized units an hour for the rest of the term.
    quantities = sorted(row["CommitmentDiscountQuantity"] for row in one_time)
    assert quantities[0] == 24 * 7992


def test_each_reservation_is_billed_for_its_own_hours(teaching_run: BillRun) -> None:
    fees = _fees(teaching_run, "RIFee")
    hours = {
        (row["product_instance_type"], row["line_item_usage_start_date"].day): int(
            row["reservation_units_per_reservation"]
        )
        for row in fees
        if row["reservation_number_of_reservations"] != "1"
    }
    assert hours == {("m5.large", 30): 48, ("c5.xlarge", 1): 24, ("c5.xlarge", 2): 48}


def test_the_old_reservation_ends_at_the_exchange(tmp_path: Path) -> None:
    """A bill closed before the exchange still shows the end that was bought."""
    config = teaching_scenario("convertible_exchange")
    config["scripted_events"][2]["hour"] = 60
    run = run_bill(config, tmp_path)
    ends = {
        (row["line_item_usage_start_date"].month, row["reservation_start_time"][:10]): row[
            "reservation_end_time"
        ]
        for row in _fees(run, "RIFee")
        if row["reservation_number_of_reservations"] in ("3", "4")
    }
    assert ends[1, "2023-12-31"] == "2024-12-29T23:59:59.000Z"
    assert ends[2, "2023-12-31"] == "2024-02-01T11:59:59.000Z"
    assert_outputs_agree(run)


def test_the_new_reservation_covers_the_moved_workload(teaching_run: BillRun) -> None:
    usage = [
        (teaching_run.hour(row["line_item_usage_start_date"]), row["line_item_line_item_type"])
        for row in teaching_run.cur
        if row["line_item_usage_type"] == "BoxUsage:c5.xlarge"
    ]
    assert {kind for hour, kind in usage if hour < 48} == {"Usage"}
    assert {kind for hour, kind in usage if hour >= 48} == {"DiscountedUsage"}


def test_ground_truth_records_the_exchange_once(teaching_run: BillRun) -> None:
    first, second = _exchanges(teaching_run)
    assert first["source_value"] == pytest.approx(2159.8106, abs=1e-4)
    assert first["target_value"] >= first["source_value"]
    assert second["source_commitment_ids"][0] == first["commitment_id"]
    assert not [r for r in teaching_run.truth if r["event_type"] == "commitment_expiration"]

    document = json.loads(
        (teaching_run.output_dir / "ground_truth" / "contract_truth.json").read_text()
    )
    by_name = {entry["name"]: entry for entry in document["commitments"]}
    assert by_name["ri-api"]["exchanged_for"] == by_name["ri-api-c5"]["commitment_id"]
    assert by_name["ri-api-c5"]["exchanged_from"] == [by_name["ri-api"]["commitment_id"]]
    assert by_name["ri-api-c5"]["true_up"] == pytest.approx(first["true_up"])
    assert by_name["ri-api-c5"]["upfront_amount"] == pytest.approx(
        _fees(teaching_run, "Fee")[0]["reservation_upfront_value"]
    )
    assert by_name["ri-api"]["true_up"] is None


def test_a_discount_applies_to_the_true_up(tmp_path: Path) -> None:
    run = run_bill(teaching_scenario("convertible_exchange") | {"discount": DISCOUNT}, tmp_path)
    gross = sum(row["line_item_unblended_cost"] for row in _fees(run, "Fee"))
    one_time = [row for row in run.focus if row["ChargeFrequency"] == "One-Time"]
    assert float(sum(row["BilledCost"] for row in one_time)) == pytest.approx(0.9 * gross)
    billed = sum(row["line_item_unblended_cost"] for row in run.cur)
    assert float(sum(row["BilledCost"] for row in run.focus)) == pytest.approx(billed)


def test_an_expired_exchange_keeps_what_it_cost(tmp_path: Path) -> None:
    """Ending the new reservation early does not change the upfront charge already made."""
    config = teaching_scenario("convertible_exchange")
    config["scripted_events"] = [
        *config["scripted_events"][:3],
        {"hour": 90, "action": "expire_commitment", "name": "ri-api-c5"},
    ]
    run = run_bill(config, tmp_path)
    (fee,) = _fees(run, "Fee")
    assert fee["line_item_unblended_cost"] == pytest.approx(_exchanges(run)[0]["true_up"])
    assert fee["reservation_upfront_value"] == pytest.approx(3 * 514 * 7992 / 8760)
    assert_outputs_agree(run)


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, "no source_commitments"),
        ({"source_commitments": ["missing"]}, "no commitment is named 'missing'"),
        ({"source_commitments": ["plan"]}, "'plan' is a Savings Plan"),
        (
            {"source_commitments": ["ri-api"], "availability_zone": "us-west-2a"},
            "not a zone of region",
        ),
        ({"source_commitments": ["ri-api"], "instance_type": "zz9.large"}, "no convertible"),
    ],
)
def test_an_exchange_that_cannot_happen_is_a_warning(
    tmp_path: Path, fields: dict[str, Any], reason: str
) -> None:
    config = teaching_scenario("convertible_exchange")
    config["simulation"]["duration_hours"] = 6
    config["commitments"].append(
        {
            "type": "savings_plan",
            "name": "plan",
            "hourly_commitment": "0.01",
            "owner_account_id": "200000000000",
        }
    )
    config["scripted_events"] = [{"hour": 2, "action": "exchange_reservation", **fields}]
    run = run_bill(config, tmp_path)
    (warning,) = run.warnings()
    assert reason in warning
    assert not _exchanges(run)
    assert not _fees(run, "Fee")
    assert len(run.director.commitment_ledger.commitments) == 3
    assert run.director.pricing_loader.fallbacks == []


def test_a_mid_run_purchase_is_priced_from_its_first_hour(tmp_path: Path) -> None:
    """An idle ``discount_rate`` reservation costs the same in ground truth as on the bill."""
    config = teaching_scenario("convertible_exchange")
    config["simulation"]["duration_hours"] = 6
    config["commitments"] = config["commitments"][:1]
    config["scripted_events"] = [
        {
            "hour": 3,
            "action": "purchase_reserved_instance",
            "instance_type": "r5.large",
            "discount_rate": "0.5",
        }
    ]
    run = run_bill(config, tmp_path)
    assert_outputs_agree(run)
    amortized = [r["total_expected_cost"] for r in run.checkpoints().values()]
    assert amortized[3] - amortized[2] == pytest.approx(0.126 / 2)
