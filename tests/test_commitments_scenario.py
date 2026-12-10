"""Scenario, scripted-action and director wiring for commitments (WP-04).

WP-04 adds the ``commitments:`` block to the scenario vocabulary, the three
commitment actions to scripted events, and a director mixin that registers and
expires commitments in a ``CommitmentLedger``. The hard invariant throughout is
that the zero-commitment path stays byte-identical: a scenario without
commitments must not draw from ``world.random`` or schedule anything new, so
every existing scenario and golden output is unchanged.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.commitments.models import (
    CommitmentTerm,
    ReservedInstanceCommitment,
    RIScope,
    SavingsPlanCommitment,
)
from curgen.director import FluxDirector
from curgen.scenario import (
    ReservedInstanceConfig,
    SavingsPlanConfig,
    ScenarioConfig,
    ScenarioValidationError,
    load_scenario,
)
from curgen.zones import resolve_availability_zone

SIM_START = datetime(2024, 1, 1, 0, 0, 0)
ACCOUNT_ID = "123456789012"
SECOND_ACCOUNT_ID = "210987654321"

_RI_ID = re.compile(r"^ri-[0-9a-f]{16}$")
_SUBSCRIPTION_ID = re.compile(r"^\d{10}$")
_SP_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _utc(value: datetime) -> datetime:
    """Attach UTC to a naive datetime, matching the models' normalization."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _base_scenario(**overrides: Any) -> dict[str, Any]:
    """Minimal 48-hour, single-account scenario as a plain dict."""
    data: dict[str, Any] = {
        "scenario_name": "commitments",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": [{"id": ACCOUNT_ID, "name": "Test", "regions": ["us-east-1"]}],
        },
    }
    data.update(overrides)
    return data


def _write_scenario(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _load(tmp_path: Path, data: dict[str, Any]) -> ScenarioConfig:
    return load_scenario(str(_write_scenario(tmp_path, data)))


def _load_error(tmp_path: Path, data: dict[str, Any]) -> str:
    with pytest.raises(ScenarioValidationError) as excinfo:
        _load(tmp_path, data)
    return str(excinfo.value)


def _director(
    tmp_path: Path,
    *,
    commitments: list[dict[str, Any]] | None = None,
    scripted_events: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    seed: int = 42,
    output_name: str = "out",
) -> FluxDirector:
    data = _base_scenario(seed=seed)
    if commitments is not None:
        data["commitments"] = commitments
    if scripted_events is not None:
        data["scripted_events"] = scripted_events
    if accounts is not None:
        data["simulation"]["accounts"] = accounts
    scenario = ScenarioConfig.model_validate(data)
    return FluxDirector(scenario=scenario, output_dir=tmp_path / output_name)


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------


class TestCommitmentConfigLoading:
    def test_minimal_ec2_ri_defaults(self, tmp_path: Path) -> None:
        config = _load(
            tmp_path,
            _base_scenario(
                commitments=[
                    {
                        "type": "reserved_instance",
                        "region": "us-east-1",
                        "instance_type": "m5.large",
                    }
                ]
            ),
        )

        commitment = config.commitments[0]
        assert isinstance(commitment, ReservedInstanceConfig)
        assert commitment.service == "ec2"
        assert commitment.operating_system == "Linux"
        assert commitment.tenancy == "Shared"
        assert commitment.scope is RIScope.REGION
        assert commitment.count == 1

    def test_rds_ri_keeps_platform_fields_unset(self, tmp_path: Path) -> None:
        config = _load(
            tmp_path,
            _base_scenario(
                commitments=[
                    {
                        "type": "reserved_instance",
                        "service": "rds",
                        "region": "us-east-1",
                        "instance_type": "db.r5.xlarge",
                        "engine": "postgres",
                        "deployment_option": "Multi-AZ",
                    }
                ]
            ),
        )

        commitment = config.commitments[0]
        assert isinstance(commitment, ReservedInstanceConfig)
        assert commitment.operating_system is None
        assert commitment.tenancy is None
        assert commitment.engine == "postgres"
        assert commitment.deployment_option == "Multi-AZ"

    def test_compute_savings_plan(self, tmp_path: Path) -> None:
        config = _load(
            tmp_path,
            _base_scenario(commitments=[{"type": "savings_plan", "hourly_commitment": "1.25"}]),
        )

        commitment = config.commitments[0]
        assert isinstance(commitment, SavingsPlanConfig)
        assert commitment.hourly_commitment == Decimal("1.25")
        assert commitment.region is None
        assert commitment.instance_type_family is None

    def test_ec2_instance_savings_plan_scope(self, tmp_path: Path) -> None:
        config = _load(
            tmp_path,
            _base_scenario(
                commitments=[
                    {
                        "type": "savings_plan",
                        "hourly_commitment": "2",
                        "offering_type": "EC2InstanceSavingsPlans",
                        "region": "us-east-1",
                        "instance_type_family": "m5",
                    }
                ]
            ),
        )

        commitment = config.commitments[0]
        assert isinstance(commitment, SavingsPlanConfig)
        assert commitment.region == "us-east-1"
        assert commitment.instance_type_family == "m5"

    @pytest.mark.parametrize(
        ("commitment", "message"),
        [
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "owner_account_id": "999999999999",
                },
                "not a declared account id",
            ),
            (
                {
                    "type": "reserved_instance",
                    "service": "s3",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                },
                "cannot carry Reserved Instances",
            ),
            (
                {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5large"},
                "is not '<family>.<size>'",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "scope": "Availability Zone",
                },
                "availability_zone is required",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "availability_zone": "us-east-1a",
                },
                "availability_zone is only valid",
            ),
            (
                {
                    "type": "reserved_instance",
                    "service": "rds",
                    "region": "us-east-1",
                    "instance_type": "db.r5.xlarge",
                    "operating_system": "Linux",
                },
                "only valid for ec2 commitments",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "discount_rate": "0.2",
                    "effective_rate": "0.1",
                },
                "mutually exclusive",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "discount_rate": "1",
                },
                "less than 1",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "count": 0,
                },
                "greater than or equal to 1",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "duration_hours": 0,
                },
                "greater than 0",
            ),
            (
                {"type": "savings_plan", "hourly_commitment": "1", "region": "us-east-1"},
                "region is only valid",
            ),
            (
                {
                    "type": "savings_plan",
                    "hourly_commitment": "1",
                    "offering_type": "EC2InstanceSavingsPlans",
                    "region": "us-east-1",
                },
                "instance_type_family is required",
            ),
            (
                {"type": "savings_plan"},
                "hourly_commitment",
            ),
            (
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "foo": "bar",
                },
                "Extra inputs are not permitted",
            ),
        ],
    )
    def test_rejections(self, tmp_path: Path, commitment: dict[str, Any], message: str) -> None:
        error = _load_error(tmp_path, _base_scenario(commitments=[commitment]))
        assert message in error


# ---------------------------------------------------------------------------
# Baseline, mid-run and scripted behaviour
# ---------------------------------------------------------------------------


class TestCommitmentTimeline:
    def test_start_hour_null_is_baseline(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5.large"}
            ],
        )
        director.run()

        commitments = director.commitment_ledger.commitments
        assert len(commitments) == 1
        ri = commitments[0]
        assert isinstance(ri, ReservedInstanceCommitment)
        assert ri.is_baseline is True
        expected_start = _utc(SIM_START - timedelta(days=30))
        assert ri.start_time == expected_start
        assert ri.end_time == expected_start + timedelta(hours=CommitmentTerm.ONE_YEAR.hours)

    def test_negative_start_hour_is_baseline(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[{"type": "savings_plan", "hourly_commitment": "1", "start_hour": -24}],
        )
        director.run()

        commitment = director.commitment_ledger.commitments[0]
        assert commitment.is_baseline is True
        assert commitment.start_time == _utc(SIM_START - timedelta(hours=24))

    def test_positive_start_hour_is_mid_run(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "start_hour": 6,
                }
            ],
        )
        director.run()

        commitment = director.commitment_ledger.commitments[0]
        assert commitment.is_baseline is False
        assert commitment.start_time == _utc(SIM_START + timedelta(hours=6))
        assert commitment not in director.commitment_ledger.active_at(_utc(SIM_START))
        assert commitment in director.commitment_ledger.active_at(
            _utc(SIM_START + timedelta(hours=6))
        )

    def test_duration_hours_shortens_the_term(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "start_hour": 0,
                    "duration_hours": 12,
                }
            ],
        )
        director.run()

        commitment = director.commitment_ledger.commitments[0]
        assert commitment.end_time == commitment.start_time + timedelta(hours=12)

    def test_scripted_purchases_register_mid_run(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            accounts=[
                {"id": ACCOUNT_ID, "name": "First", "regions": ["us-east-1"]},
                {"id": SECOND_ACCOUNT_ID, "name": "Second", "regions": ["eu-west-1"]},
            ],
            scripted_events=[
                {
                    "hour": 2,
                    "action": "purchase_reserved_instance",
                    "instance_type": "c5.large",
                    "name": "mid-ri",
                    "account_id": SECOND_ACCOUNT_ID,
                },
                {"hour": 3, "action": "purchase_savings_plan", "hourly_commitment": "3.5"},
            ],
        )
        director.run()

        purchases = [c for c in director.commitment_ledger.commitments if not c.is_baseline]
        assert len(purchases) == 2
        ri = next(c for c in purchases if isinstance(c, ReservedInstanceCommitment))
        sp = next(c for c in purchases if isinstance(c, SavingsPlanCommitment))

        assert ri.start_time == _utc(SIM_START + timedelta(hours=2))
        assert sp.start_time == _utc(SIM_START + timedelta(hours=3))
        assert ri.owner_account_id == SECOND_ACCOUNT_ID
        assert sp.owner_account_id == ACCOUNT_ID
        assert ri.name == "mid-ri"
        assert _RI_ID.fullmatch(ri.commitment_id)
        assert _SUBSCRIPTION_ID.fullmatch(ri.subscription_id)
        assert ri.arn == (
            f"arn:aws:ec2:eu-west-1:{SECOND_ACCOUNT_ID}:reserved-instances/{ri.commitment_id}"
        )
        assert _SP_ID.fullmatch(sp.commitment_id)
        assert sp.arn == f"arn:aws:savingsplans::{ACCOUNT_ID}:savingsplan/{sp.commitment_id}"

    def test_expire_by_name_truncates_end_time(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "name": "base-ri",
                }
            ],
            scripted_events=[{"hour": 10, "action": "expire_commitment", "name": "base-ri"}],
        )
        director.run()

        commitment = director.commitment_ledger.commitments[0]
        assert commitment.end_time == _utc(SIM_START + timedelta(hours=10))

    def test_expiring_unknown_identifier_is_a_no_op(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5.large"}
            ],
        )
        director.run()
        before = director.commitment_ledger.commitments
        assert len(before) == 1

        assert (
            director.expire_commitment("does-not-exist", _utc(SIM_START + timedelta(hours=5)))
            is False
        )
        assert director.commitment_ledger.commitments == before

    def test_expiring_a_finished_commitment_returns_false(self, tmp_path: Path) -> None:
        director = _director(
            tmp_path,
            commitments=[
                {
                    "type": "reserved_instance",
                    "region": "us-east-1",
                    "instance_type": "m5.large",
                    "name": "short-ri",
                    "start_hour": 0,
                    "duration_hours": 4,
                }
            ],
        )
        director.run()
        identifier = director.commitment_ledger.commitments[0].commitment_id

        assert director.expire_commitment(identifier, _utc(SIM_START + timedelta(hours=2)))
        assert not director.expire_commitment(identifier, _utc(SIM_START + timedelta(hours=3)))


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------

_DETERMINISM_COMMITMENTS: list[dict[str, Any]] = [
    {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5.large"},
    {"type": "savings_plan", "hourly_commitment": "1"},
]
_DETERMINISM_EVENTS: list[dict[str, Any]] = [
    {"hour": 1, "action": "purchase_reserved_instance", "instance_type": "c5.large"},
    {"hour": 2, "action": "purchase_savings_plan", "hourly_commitment": "2"},
]


def _commitment_identifiers(director: FluxDirector) -> list[tuple[str, str, str]]:
    """(commitment_id, arn, subscription_id) per commitment, in purchase order."""
    return [
        (
            c.commitment_id,
            c.arn,
            c.subscription_id if isinstance(c, ReservedInstanceCommitment) else "",
        )
        for c in director.commitment_ledger.commitments
    ]


def _resource_placements(director: FluxDirector) -> list[tuple[str, str | None]]:
    """(resource_id, seed-derived availability zone) for every resource, sorted."""
    return sorted(
        (
            resource.id,
            resolve_availability_zone(resource.id, resource.region, resource.availability_zone),
        )
        for resource in director.world.get_all_resources()
    )


class TestCommitmentDeterminism:
    def test_same_seed_reproduces_identifiers(self, tmp_path: Path) -> None:
        first = _director(
            tmp_path,
            commitments=_DETERMINISM_COMMITMENTS,
            scripted_events=_DETERMINISM_EVENTS,
            output_name="first",
        )
        second = _director(
            tmp_path,
            commitments=_DETERMINISM_COMMITMENTS,
            scripted_events=_DETERMINISM_EVENTS,
            output_name="second",
        )
        first.run()
        second.run()

        assert _commitment_identifiers(first) == _commitment_identifiers(second)
        assert len(_commitment_identifiers(first)) == 4

    def test_different_seed_produces_different_ids(self, tmp_path: Path) -> None:
        first = _director(
            tmp_path,
            commitments=_DETERMINISM_COMMITMENTS,
            scripted_events=_DETERMINISM_EVENTS,
            seed=42,
            output_name="seed42",
        )
        second = _director(
            tmp_path,
            commitments=_DETERMINISM_COMMITMENTS,
            scripted_events=_DETERMINISM_EVENTS,
            seed=43,
            output_name="seed43",
        )
        first.run()
        second.run()

        assert {c.commitment_id for c in first.commitment_ledger.commitments} != {
            c.commitment_id for c in second.commitment_ledger.commitments
        }

    def test_empty_commitments_do_not_touch_the_random_stream(self, tmp_path: Path) -> None:
        omitted = _director(tmp_path, output_name="omitted")
        empty = _director(tmp_path, commitments=[], output_name="empty")

        assert omitted.world.random.getstate() == empty.world.random.getstate()
        assert omitted.commitment_ledger.is_empty
        assert empty.commitment_ledger.is_empty

        omitted.run()
        empty.run()
        assert omitted.commitment_ledger.is_empty
        assert empty.commitment_ledger.is_empty

    def test_commitment_does_not_shift_resource_stream(self, tmp_path: Path) -> None:
        """A commitment purchase must not perturb later resource IDs or zones.

        Resource IDs draw from ``world.random`` and their seed-derived
        Availability Zones derive from the resource ID, so a commitment that
        consumed ``world.random`` state would shift every resource launched
        after it. Commitment IDs now draw from ``world.commitment_random``, so
        the same scenario runs byte-identically with and without a commitment
        purchase before the resource launches.
        """
        events = [
            {"hour": 1, "action": "launch_instances", "instance_type": "m5.large", "count": 3}
        ]
        commitments = [
            {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5.large"},
            {"type": "savings_plan", "hourly_commitment": "1"},
        ]

        with_commitments = _director(
            tmp_path,
            commitments=commitments,
            scripted_events=events,
            output_name="with",
        )
        without_commitments = _director(
            tmp_path,
            scripted_events=events,
            output_name="without",
        )
        with_commitments.run()
        without_commitments.run()

        with_placements = _resource_placements(with_commitments)
        without_placements = _resource_placements(without_commitments)

        assert len(with_placements) == 3
        assert with_placements == without_placements
