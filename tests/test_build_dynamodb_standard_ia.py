"""The DynamoDB Standard-IA builder: reads AWS's offer and adds only its own rates.

The offer here is a small synthetic file shaped like the public AWS Price List offer, so the
builder is tested without network access or a downloaded offer file.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import build_dynamodb_standard_ia as builder  # noqa: E402

DATE = "2026-12-10"
UNITS = {
    "ReadCapacityUnit-Hrs": ("ReadCapacityUnit-Hrs", "0.0001600000"),
    "WriteCapacityUnit-Hrs": ("WriteCapacityUnit-Hrs", "0.0008100000"),
    "ReadRequestUnits": ("ReadRequestUnits", "0.0000001550"),
    "WriteRequestUnits": ("WriteRequestUnits", "0.0000007800"),
    "TimedStorage-ByteHrs": ("GB-Mo", "0.1000000000"),
}
RATES = {
    "provisioned": {
        "read_capacity_unit_per_hour": 0.00016,
        "write_capacity_unit_per_hour": 0.00081,
    },
    "on_demand": {"read_request_per_million": 0.155, "write_request_per_million": 0.78},
    "storage": {"gb_month_price": 0.1},
}


def offer() -> dict[str, Any]:
    """Both table classes in two regions; the Standard rows carry a price that must not be read."""
    products: dict[str, Any] = {}
    terms: dict[str, Any] = {}
    for region, prefix in (("us-east-1", ""), ("eu-west-1", "EU-")):
        for usage_type, (unit, price) in UNITS.items():
            for table_class, usd in (("", "9.0"), ("IA-", price)):
                sku = f"{prefix}{table_class}{usage_type}"
                products[sku] = {"attributes": {"usagetype": sku, "regionCode": region}}
                terms[sku] = {
                    "TERM": {
                        "priceDimensions": {
                            "DIM": {
                                "beginRange": "0",
                                "endRange": "Inf",
                                "unit": unit,
                                "pricePerUnit": {"USD": usd},
                            }
                        }
                    }
                }
    return {
        "offerCode": "AmazonDynamoDB",
        "version": "v1",
        "publicationDate": f"{DATE}T00:00:00Z",
        "products": products,
        "terms": {"OnDemand": terms},
    }


def artifact() -> dict[str, Any]:
    return {
        "version": "2.7.0",
        "services": {
            "dynamodb": {
                region: {"storage": {"gb_per_hour": 0.000342}}
                for region in ("us-east-1", "eu-west-1")
            },
            "s3": {"us-east-1": {"kept": 1}},
        },
        "provenance": {
            "offers": {"AmazonDynamoDB": DATE},
            "curation_notes": "First; DynamoDB: Standard table class only; last.",
        },
    }


def test_adds_the_ia_rates_and_changes_nothing_else() -> None:
    before = artifact()
    built = builder.with_standard_ia(before, offer())
    assert before == artifact(), "the builder must not mutate its input"

    expected = artifact()
    expected["version"] = builder.SCHEMA_VERSION
    for block in expected["services"]["dynamodb"].values():
        block["standard_ia"] = RATES
    notes = built["provenance"].pop("curation_notes")
    del expected["provenance"]["curation_notes"]
    assert built == expected
    assert "Standard table class only" not in notes
    assert notes.startswith("First; DynamoDB: ") and notes.endswith(builder.CURATION_NOTE)


def test_running_again_changes_nothing() -> None:
    built = builder.with_standard_ia(artifact(), offer())
    assert builder.with_standard_ia(built, offer()) == built


def test_an_unusable_offer_is_refused() -> None:
    sku = "EU-IA-TimedStorage-ByteHrs"

    missing = offer()
    del missing["products"][sku]
    with pytest.raises(ValueError, match=f"eu-west-1: expected one {sku} product, got 0"):
        builder.with_standard_ia(artifact(), missing)

    duplicate = offer()
    duplicate["products"]["OTHER"] = duplicate["products"][sku]
    with pytest.raises(ValueError, match="got 2"):
        builder.with_standard_ia(artifact(), duplicate)

    tiered = offer()
    dimensions = tiered["terms"]["OnDemand"][sku]["TERM"]["priceDimensions"]
    dimensions["NEXT"] = dimensions["DIM"] | {"beginRange": "25"}
    dimensions["DIM"] = dimensions["DIM"] | {"endRange": "25"}
    with pytest.raises(ValueError, match="has 2 tiers, expected one"):
        builder.with_standard_ia(artifact(), tiered)

    wrong_unit = offer()
    wrong_unit["terms"]["OnDemand"][sku]["TERM"]["priceDimensions"]["DIM"]["unit"] = "GB"
    with pytest.raises(ValueError, match="expected unit 'GB-Mo', got 'GB'"):
        builder.with_standard_ia(artifact(), wrong_unit)

    with pytest.raises(ValueError, match=f"are dated {DATE}"):
        builder.with_standard_ia(artifact(), offer() | {"publicationDate": "2026-12-16T00:00:00Z"})


def test_main_writes_a_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(builder.build_volume_tiers, "script_commit", lambda _path: "abc")
    monkeypatch.setattr(builder.build_volume_tiers, "origin", lambda _path: "test origin")
    source, base = tmp_path / "offer.json", tmp_path / "artifact.json"
    source.write_text(json.dumps(offer()))
    base.write_text(json.dumps(artifact()))
    handoff = tmp_path / "handoff"
    assert builder.main([str(source), str(handoff), "--artifact", str(base)]) == 0
    manifest = json.loads((handoff / "manifest.json").read_text())
    assert (manifest["exporter_commit"], manifest["data_snapshot"]) == ("abc", "AmazonDynamoDB v1")
    assert manifest["note"].endswith("About that file: test origin")

    stale = copy.deepcopy(offer()) | {"offerCode": "AmazonS3"}
    source.write_text(json.dumps(stale))
    assert builder.main([str(source), str(tmp_path / "none"), "--artifact", str(base)]) == 1
    assert not (tmp_path / "none").exists()
