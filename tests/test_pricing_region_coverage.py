"""The bundled artifact prices every service in the same 36 regions, and scenarios accept them all.

A service that lost a region would bill at a fallback price there, and a region the scenario
validator rejects could not be used although the data prices it. ``docs/reference/pricing.md`` has
the generated human-readable table.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.scenario import AccountConfig

PRICING_PATH = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"

#: The 36 standard AWS regions the delivery contract fixes. GovCloud is included;
#: Local Zones, Wavelength Zones and Outposts are not.
EXPECTED_REGION_COUNT = 36


@pytest.fixture(scope="module")
def artifact() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(PRICING_PATH.read_text())
    return data


def test_every_service_exports_the_same_36_standard_regions(artifact: dict[str, Any]) -> None:
    services = {service: set(regions) for service, regions in artifact["services"].items()}
    reference = services["ec2"]
    assert len(reference) == EXPECTED_REGION_COUNT
    assert {"us-gov-east-1", "us-gov-west-1"} <= reference
    mismatched = {
        service: sorted(reference ^ regions)
        for service, regions in services.items()
        if regions != reference
    }
    assert mismatched == {}


def test_region_validator_accepts_every_exported_region(artifact: dict[str, Any]) -> None:
    """A region the artifact prices must be loadable in a scenario."""
    regions = sorted(artifact["services"]["ec2"])
    assert AccountConfig(id="123456789012", name="Test", regions=regions).regions == regions


def test_region_validator_rejects_an_unknown_prefix() -> None:
    with pytest.raises(ValidationError, match="Invalid region"):
        AccountConfig(id="123456789012", name="Test", regions=["zz-nowhere-1"])


def test_every_schema_service_was_exported_not_carried_over(artifact: dict[str, Any]) -> None:
    schema = json.loads(PRICING_PATH.with_name("aws_pricing.schema.json").read_text())
    declared = schema["properties"]["services"]["properties"]
    planned = {service for service, node in declared.items() if node.get("x-planned")}
    # A planned service is asked for before its first delivery, so it may be absent.
    assert set(artifact["services"]) | planned == set(declared)
    provenance = artifact["provenance"]
    assert set(provenance["exported_services"]) == set(artifact["services"])
    assert provenance["preserved_services"] == []
