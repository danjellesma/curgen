"""Locks in the region coverage of the bundled pricing artifact (schema 2.2.0).

The 2026-11 delivery exports all 20 services for the same 36 standard AWS
regions, GovCloud included. This replaced the earlier snapshot, where only six
services carried more than one region and everything else fell back to the flat
``DEFAULT_HOURLY_PRICE`` outside ``us-east-1``.

The scenario region validator has to accept every one of those region codes --
including the ``il-``, ``mx-`` and ``us-gov-`` prefixes that a stale allowlist
rejected -- because the data can now price them. This test holds the data, the
validator and the recorded provenance together so a future export cannot widen
the region set without the validator being updated, and a service cannot quietly
lose a region.

See also docs/reference/pricing.md for the generated human-readable table.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.scenario import AccountConfig

PRICING_PATH = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"

# All 21 services CURGen's pricing artifact carries (20 implemented + bedrock planned).
ALL_SERVICES = {
    "ec2",
    "lambda",
    "dynamodb",
    "ebs",
    "elb",
    "eks",
    "ecs",
    "opensearch",
    "elasticache",
    "redshift",
    "rds",
    "s3",
    "sqs",
    "sns",
    "natgateway",
    "cloudfront",
    "cloudwatchlogs",
    "kms",
    "secretsmanager",
    "apigateway",
    "bedrock",
}

#: The 36 standard AWS regions the delivery contract fixes. GovCloud is included;
#: Local Zones, Wavelength Zones and Outposts are not.
EXPECTED_REGION_COUNT = 36

#: Prefixes introduced by this delivery that the old allowlist rejected. `us-gov-`
#: is a subset of `us-` but is named explicitly so a narrower future allowlist
#: cannot silently drop GovCloud.
NEWLY_ACCEPTED_PREFIXES = ("il-", "mx-", "us-gov-")


def _load_pricing_data() -> dict:
    return json.loads(PRICING_PATH.read_text())


def _region_sets() -> dict[str, set[str]]:
    services = _load_pricing_data()["services"]
    return {service: set(regions) for service, regions in services.items()}


def _exported_regions() -> set[str]:
    sets = _region_sets()
    return set().union(*sets.values())


def test_all_services_are_accounted_for() -> None:
    assert len(ALL_SERVICES) == 21
    assert set(_load_pricing_data()["services"]) == ALL_SERVICES


def test_every_service_exports_the_same_36_standard_regions() -> None:
    """Whole regions only: every service carries the full contract region set."""
    region_sets = _region_sets()
    reference = region_sets["ec2"]
    assert len(reference) == EXPECTED_REGION_COUNT

    mismatched = {
        service: sorted(reference ^ regions)
        for service, regions in region_sets.items()
        if regions != reference
    }
    assert not mismatched, f"services disagree on the exported region set: {mismatched}"


def test_exported_regions_include_govcloud_and_the_new_prefixes() -> None:
    regions = _exported_regions()
    assert {"us-gov-east-1", "us-gov-west-1"} <= regions
    for prefix in NEWLY_ACCEPTED_PREFIXES:
        assert any(region.startswith(prefix) for region in regions), (
            f"no exported region uses the {prefix!r} prefix"
        )


@pytest.mark.parametrize("region", sorted(_exported_regions()))
def test_region_validator_accepts_every_exported_region(region: str) -> None:
    """A region the artifact prices must be loadable in a scenario."""
    account = AccountConfig(id="123456789012", name="Test", regions=[region])
    assert account.regions == [region]


def test_region_validator_rejects_an_unknown_prefix() -> None:
    with pytest.raises(ValidationError, match="Invalid region"):
        AccountConfig(id="123456789012", name="Test", regions=["zz-nowhere-1"])


def test_provenance_accounts_for_every_exported_service() -> None:
    data = _load_pricing_data()
    provenance = data["provenance"]
    assert set(provenance["exported_services"]) == ALL_SERVICES
    assert provenance["preserved_services"] == []


def test_pricing_json_has_no_untracked_services() -> None:
    """Every service key in aws_pricing.json must be one of the 20 tracked services."""
    untracked = set(_load_pricing_data()["services"]) - ALL_SERVICES
    assert not untracked, (
        f"aws_pricing.json has services not tracked by this coverage test: {untracked}. "
        "Add them to ALL_SERVICES and classify them above."
    )
