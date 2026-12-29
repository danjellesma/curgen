"""Tests for the commitment models.

Covers: ReservedInstanceCommitment and SavingsPlanCommitment validation (scope,
platform, deployment option, rate overrides, time windows, UTC normalization),
the deterministic ID and ARN helpers, and CommitmentLedger insertion ordering,
expiry and time-window queries.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from curgen.commitments import (
    CommitmentLedger,
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    RIOfferingClass,
    RIScope,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
    build_ri_arn,
    build_sp_arn,
    generate_ri_id,
    generate_sp_id,
    generate_subscription_id,
)

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)


def _make_ri(**overrides: object) -> ReservedInstanceCommitment:
    """Build a valid regional EC2 Reserved Instance, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "ri-0000000000000001",
        "arn": "arn:aws:ec2:us-east-1:123456789012:reserved-instances/ri-0000000000000001",
        "subscription_id": "1234567890",
        "owner_account_id": "123456789012",
        "service": "ec2",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "count": 1,
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(hours=24),
    }
    values.update(overrides)
    return ReservedInstanceCommitment(**values)


def _make_sp(**overrides: object) -> SavingsPlanCommitment:
    """Build a valid Compute Savings Plan, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "sp-00000000-0000-0000-0000-000000000001",
        "arn": "arn:aws:savingsplans::123456789012:savingsplan/sp-00000000-0000-0000-0000-000000000001",
        "owner_account_id": "123456789012",
        "offering_type": SavingsPlanOfferingType.COMPUTE,
        "hourly_commitment": Decimal("1"),
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(hours=24),
    }
    values.update(overrides)
    return SavingsPlanCommitment(**values)


def _ledger_with_ri(
    *, name: str = "alpha", end_hours: int = 10
) -> tuple[CommitmentLedger, ReservedInstanceCommitment]:
    """Build a ledger holding one named RI that runs for ``end_hours``."""
    commitment = _make_ri(
        commitment_id="ri-a",
        name=name,
        start_time=ANCHOR,
        end_time=ANCHOR + timedelta(hours=end_hours),
    )
    ledger = CommitmentLedger()
    ledger.add(commitment)
    return ledger, commitment


def test_commitment_term_hours() -> None:
    assert CommitmentTerm.ONE_YEAR.hours == 8760
    assert CommitmentTerm.THREE_YEAR.hours == 26280


def test_valid_regional_ec2_ri_defaults() -> None:
    ri = _make_ri()

    assert ri.instance_family == "m5"
    assert ri.operating_system == "Linux"
    assert ri.tenancy == "Shared"
    assert ri.scope is RIScope.REGION
    assert ri.availability_zone is None
    assert ri.offering_class is RIOfferingClass.STANDARD
    assert ri.term is CommitmentTerm.ONE_YEAR
    assert ri.payment_option is PaymentOption.NO_UPFRONT
    assert ri.sharing_enabled is True
    assert ri.is_baseline is False
    assert ri.tags == {}
    assert ri.name is None


def test_ec2_platform_defaults_do_not_leak_into_other_services() -> None:
    ri = _make_ri(service="rds", instance_type="db.r5.xlarge", engine="postgres")

    assert ri.instance_family == "db.r5"
    assert ri.operating_system is None
    assert ri.tenancy is None


_RDS: dict[str, object] = {"service": "rds", "instance_type": "db.r5.xlarge"}


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"instance_family": "m6"}, "does not match"),
        ({"scope": RIScope.AVAILABILITY_ZONE}, "availability_zone is required"),
        ({"availability_zone": "us-east-1a"}, "only valid for Availability Zone scope"),
        ({**_RDS, "operating_system": "Linux"}, "only valid for ec2"),
        ({**_RDS, "tenancy": "Shared"}, "only valid for ec2"),
        ({**_RDS, "deployment_option": "Two-AZ"}, "deployment_option must be one of"),
        (
            {
                "service": "elasticache",
                "instance_type": "cache.r6g.large",
                "deployment_option": "Multi-AZ",
            },
            "only valid for rds",
        ),
        ({"engine": "postgres"}, "engine is not valid for ec2"),
        ({"service": "s3"}, "cannot carry Reserved Instances"),
        ({"count": 0}, "greater than or equal to 1"),
        ({"unexpected_field": "value"}, "Extra inputs are not permitted"),
        ({"discount_rate": Decimal("0")}, "discount_rate must satisfy"),
        ({"discount_rate": Decimal("1")}, "discount_rate must satisfy"),
        ({"effective_rate": Decimal("0")}, "effective_rate must be strictly positive"),
        (
            {"discount_rate": Decimal("0.3"), "effective_rate": Decimal("0.1")},
            "mutually exclusive",
        ),
        ({"end_time": ANCHOR}, "end_time must be after start_time"),
    ],
)
def test_invalid_reserved_instances_are_rejected(overrides: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _make_ri(**overrides)


@pytest.mark.parametrize("make", [_make_ri, _make_sp])
def test_times_are_normalized_to_utc(
    make: Callable[..., ReservedInstanceCommitment | SavingsPlanCommitment],
) -> None:
    """Naive times read as UTC and other zones convert, or the active hours shift."""
    commitment = make(
        start_time=datetime(2026, 1, 1, 5),
        end_time=datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=2))),
    )

    assert commitment.start_time == datetime(2026, 1, 1, 5, tzinfo=UTC)
    assert commitment.end_time == datetime(2026, 1, 1, 6, tzinfo=UTC)
    assert commitment.end_time.utcoffset() == timedelta(0)


def test_compute_sp_defaults() -> None:
    sp = _make_sp()

    assert sp.term is CommitmentTerm.ONE_YEAR
    assert sp.payment_option is PaymentOption.NO_UPFRONT
    assert sp.sharing_enabled is True
    assert sp.is_baseline is False


_INSTANCE_SP: dict[str, object] = {
    "offering_type": SavingsPlanOfferingType.EC2_INSTANCE,
    "region": "us-east-1",
    "instance_type_family": "m5",
}


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"region": "us-east-1"}, "region is not valid for a Compute Savings Plan"),
        ({"instance_type_family": "m5"}, "instance_type_family is not valid for a Compute"),
        ({**_INSTANCE_SP, "region": None}, "region is required"),
        ({**_INSTANCE_SP, "region": "   "}, "region is required"),
        ({**_INSTANCE_SP, "instance_type_family": None}, "instance_type_family is required"),
        ({**_INSTANCE_SP, "instance_type_family": " "}, "instance_type_family is required"),
        ({"hourly_commitment": Decimal("0")}, "greater than 0"),
        (
            {"discount_rate": Decimal("0.3"), "effective_rate": Decimal("0.1")},
            "mutually exclusive",
        ),
        ({"end_time": ANCHOR}, "end_time must be after start_time"),
    ],
)
def test_invalid_savings_plans_are_rejected(overrides: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _make_sp(**overrides)


def _ids_for_seed(seed: int) -> tuple[str, str, str]:
    rng = random.Random(seed)
    return generate_ri_id(rng), generate_subscription_id(rng), generate_sp_id(rng)


def test_id_generation_is_deterministic_for_a_fixed_seed() -> None:
    assert _ids_for_seed(1234) == _ids_for_seed(1234)


def test_generated_id_formats() -> None:
    rng = random.Random(1234)
    ri_id = generate_ri_id(rng)
    subscription_id = generate_subscription_id(rng)
    sp_id = generate_sp_id(rng)

    assert re.fullmatch(r"ri-[0-9a-f]{16}", ri_id)
    assert re.fullmatch(r"\d{10}", subscription_id)
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", sp_id)


def test_build_arns() -> None:
    assert (
        build_ri_arn("ec2", "us-east-1", "123456789012", "ri-abc123")
        == "arn:aws:ec2:us-east-1:123456789012:reserved-instances/ri-abc123"
    )
    assert (
        build_ri_arn("rds", "eu-west-1", "999999999999", "ri-xyz")
        == "arn:aws:rds:eu-west-1:999999999999:ri:ri-xyz"
    )
    assert (
        build_ri_arn("opensearch", "eu-west-1", "999999999999", "ri-xyz")
        == "arn:aws:es:eu-west-1:999999999999:reserved-instances/ri-xyz"
    )
    assert (
        build_ri_arn("elasticache", "eu-west-1", "999999999999", "ri-xyz")
        == "arn:aws:elasticache:eu-west-1:999999999999:reserved-instances/ri-xyz"
    )
    assert (
        build_sp_arn("123456789012", "sp-abc123")
        == "arn:aws:savingsplans::123456789012:savingsplan/sp-abc123"
    )


def test_ledger_preserves_insertion_order() -> None:
    ledger = CommitmentLedger()
    first = _make_ri(commitment_id="ri-b")
    second = _make_ri(commitment_id="ri-a")
    ledger.add(first)
    ledger.add(second)

    assert ledger.commitments == (first, second)


def test_ledger_rejects_duplicate_commitment_id() -> None:
    ledger = CommitmentLedger()
    ledger.add(_make_ri(commitment_id="ri-a"))
    with pytest.raises(ValueError, match="duplicate commitment_id"):
        ledger.add(_make_ri(commitment_id="ri-a"))


def test_ledger_find_by_id_name_and_miss() -> None:
    ledger = CommitmentLedger()
    named = _make_ri(commitment_id="ri-a", name="alpha")
    other = _make_ri(commitment_id="ri-b", name="beta")
    ledger.add(named)
    ledger.add(other)

    assert ledger.find("ri-a") is named
    assert ledger.find("beta") is other
    assert ledger.find("missing") is None


def test_expire_truncates_commitment_by_id_and_preserves_order() -> None:
    ledger, _ri = _ledger_with_ri()
    other = _make_ri(
        commitment_id="ri-b",
        name="beta",
        start_time=ANCHOR + timedelta(hours=1),
        end_time=ANCHOR + timedelta(hours=10),
    )
    ledger.add(other)
    timestamp = ANCHOR + timedelta(hours=4)

    shortened = ledger.expire("ri-a", timestamp)

    assert shortened is not None
    assert shortened.start_time == ANCHOR
    assert shortened.end_time == timestamp
    assert shortened.end_time.tzinfo is UTC
    assert ledger.commitments == (shortened, other)
    assert ledger.find("ri-a") is shortened


def test_expire_truncates_commitment_by_name() -> None:
    ledger, _ri = _ledger_with_ri(name="named-ri")
    timestamp = ANCHOR + timedelta(hours=3)

    shortened = ledger.expire("named-ri", timestamp)

    assert shortened is not None
    assert shortened.commitment_id == "ri-a"
    assert shortened.end_time == timestamp


@pytest.mark.parametrize("offset_hours", [0, 10])
def test_expire_at_start_or_end_is_a_noop(offset_hours: int) -> None:
    ledger, _ri = _ledger_with_ri()
    before = ledger.commitments

    assert ledger.expire("ri-a", ANCHOR + timedelta(hours=offset_hours)) is None
    assert ledger.commitments == before


def test_expire_already_expired_commitment_is_a_noop() -> None:
    ledger, _ri = _ledger_with_ri()
    assert ledger.expire("ri-a", ANCHOR + timedelta(hours=4)) is not None
    before = ledger.commitments

    assert ledger.expire("ri-a", ANCHOR + timedelta(hours=5)) is None
    assert ledger.commitments == before


def test_expire_unknown_identifier_is_a_noop() -> None:
    ledger, _ri = _ledger_with_ri()
    before = ledger.commitments

    assert ledger.expire("unknown", ANCHOR + timedelta(hours=1)) is None
    assert ledger.commitments == before


def test_active_at_uses_half_open_interval() -> None:
    ledger, ri = _ledger_with_ri()

    assert ledger.active_at(ANCHOR) == [ri]
    assert ledger.active_at(ANCHOR + timedelta(hours=10)) == []


def test_active_ris_and_sps_filter_and_sort_by_start_then_id() -> None:
    ledger = CommitmentLedger()
    late_ri = _make_ri(
        commitment_id="ri-late",
        start_time=ANCHOR + timedelta(hours=4),
        end_time=ANCHOR + timedelta(hours=10),
    )
    mid_sp = _make_sp(
        commitment_id="sp-mid",
        start_time=ANCHOR + timedelta(hours=2),
        end_time=ANCHOR + timedelta(hours=10),
    )
    early_ri = _make_ri(
        commitment_id="ri-early",
        start_time=ANCHOR,
        end_time=ANCHOR + timedelta(hours=10),
    )
    ledger.add(late_ri)
    ledger.add(mid_sp)
    ledger.add(early_ri)

    at = ANCHOR + timedelta(hours=5)
    assert ledger.active_at(at) == [early_ri, mid_sp, late_ri]
    assert ledger.active_ris_at(at) == [early_ri, late_ri]
    assert ledger.active_sps_at(at) == [mid_sp]


def test_active_ris_at_ties_break_on_commitment_id() -> None:
    ledger = CommitmentLedger()
    ri_b = _make_ri(commitment_id="ri-b", start_time=ANCHOR)
    ri_a = _make_ri(commitment_id="ri-a", start_time=ANCHOR)
    ledger.add(ri_b)
    ledger.add(ri_a)

    assert ledger.active_ris_at(ANCHOR) == [ri_a, ri_b]


def test_overlapping_excludes_touching_edges_and_sorts() -> None:
    ledger = CommitmentLedger()
    early = _make_ri(
        commitment_id="ri-a",
        start_time=ANCHOR,
        end_time=ANCHOR + timedelta(hours=10),
    )
    mid = _make_sp(
        commitment_id="sp-b",
        start_time=ANCHOR + timedelta(hours=2),
        end_time=ANCHOR + timedelta(hours=6),
    )
    late = _make_ri(
        commitment_id="ri-c",
        start_time=ANCHOR + timedelta(hours=5),
        end_time=ANCHOR + timedelta(hours=10),
    )
    ledger.add(late)
    ledger.add(mid)
    ledger.add(early)

    assert ledger.overlapping(ANCHOR + timedelta(hours=1), ANCHOR + timedelta(hours=9)) == [
        early,
        mid,
        late,
    ]
    # A window that starts where every commitment has already ended.
    assert ledger.overlapping(ANCHOR + timedelta(hours=10), ANCHOR + timedelta(hours=12)) == []
    # A window that ends where every commitment starts.
    assert ledger.overlapping(ANCHOR - timedelta(hours=2), ANCHOR) == []
    # The middle commitment's edge is touching, not overlapping.
    assert ledger.overlapping(ANCHOR + timedelta(hours=6), ANCHOR + timedelta(hours=7)) == [
        early,
        late,
    ]


def test_purchased_in_excludes_baseline_and_uses_half_open_window() -> None:
    ledger = CommitmentLedger()
    before = _make_ri(
        commitment_id="ri-before",
        start_time=ANCHOR - timedelta(hours=2),
        end_time=ANCHOR + timedelta(hours=4),
    )
    baseline = _make_ri(
        commitment_id="ri-baseline",
        start_time=ANCHOR + timedelta(hours=1),
        end_time=ANCHOR + timedelta(hours=4),
        is_baseline=True,
    )
    inside_late = _make_ri(
        commitment_id="ri-late",
        start_time=ANCHOR + timedelta(hours=3),
        end_time=ANCHOR + timedelta(hours=8),
    )
    at_end = _make_ri(
        commitment_id="ri-at-end",
        start_time=ANCHOR + timedelta(hours=4),
        end_time=ANCHOR + timedelta(hours=8),
    )
    inside_early = _make_ri(
        commitment_id="ri-early",
        start_time=ANCHOR,
        end_time=ANCHOR + timedelta(hours=8),
    )
    ledger.add(inside_late)
    ledger.add(baseline)
    ledger.add(at_end)
    ledger.add(inside_early)
    ledger.add(before)

    assert ledger.purchased_in(ANCHOR, ANCHOR + timedelta(hours=4)) == [
        inside_early,
        inside_late,
    ]
