"""The DynamoDB reserved capacity builder: reads AWS's offers and replaces only its own rates.

Offers here are small synthetic files shaped like the public AWS Price List offers, so the
builder is tested without network access or downloaded offer files.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import build_dynamodb_reserved_capacity as builder  # noqa: E402
import import_commitments_pricing as gate  # noqa: E402

DATE = "2026-12-10"


def offer(region: str = "us-east-1", prefix: str = "") -> dict[str, Any]:
    """One region's offer with a one-year read and write reservation."""
    products: dict[str, Any] = {}
    reserved: dict[str, Any] = {}
    for sku, unit, upfront, hourly in (
        ("READ", "ReadCapacityUnit-Hrs", "0.30", "0.000025"),
        ("WRITE", "WriteCapacityUnit-Hrs", "1.50", "0.000128"),
    ):
        products[sku] = {"attributes": {"usagetype": f"{prefix}{unit}", "regionCode": region}}
        reserved[sku] = {
            "TERM": {
                "termAttributes": {
                    "LeaseContractLength": "1yr",
                    "OfferingClass": "standard",
                    "PurchaseOption": "Heavy Utilization",
                },
                "priceDimensions": {
                    "UP": {"unit": "Quantity", "pricePerUnit": {"USD": upfront}},
                    "HR": {"unit": unit, "pricePerUnit": {"USD": hourly}},
                },
            }
        }
    return {
        "offerCode": "AmazonDynamoDB",
        "version": "v1",
        "publicationDate": f"{DATE}T00:00:00Z",
        "products": products,
        "terms": {"OnDemand": {}, "Reserved": reserved},
    }


def test_rows_carry_the_price_list_terms() -> None:
    read, write = builder.reserved_rows(offer("eu-west-1", "EU-"), "eu-west-1")
    assert (read["instance_type"], write["instance_type"]) == ("dynamodb.read", "dynamodb.write")
    assert (write["upfront_fee"], write["recurring_hourly_rate"]) == (1.5, 0.000128)
    assert write["effective_rate"] == pytest.approx(0.000128 + 1.5 / 8760)
    assert write["purchase_option"] == "Heavy Utilization"
    assert write["pricing_unit"] == "WriteCapacityUnit-Hrs"
    assert write["region"] == "eu-west-1"


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("products", "READ", "attributes", "usagetype"), "Other", "unexpected reserved usage"),
        (
            ("products", "READ", "attributes", "regionCode"),
            "us-west-2",
            "unexpected reserved usage",
        ),
        (("term", "termAttributes", "OfferingClass"), "convertible", "unexpected reserved term"),
        (("term", "priceDimensions", "UP", "unit"), "Hrs", "unexpected reserved term"),
        (("term", "priceDimensions", "UP", "pricePerUnit"), {"CNY": "1"}, "unexpected price"),
    ],
)
def test_an_unknown_shape_is_refused(path: tuple[str, ...], value: Any, message: str) -> None:
    changed = copy.deepcopy(offer())
    node = changed["terms"]["Reserved"]["READ"]["TERM"] if path[0] == "term" else changed
    for key in path[1:-1] if path[0] == "term" else path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(ValueError, match=message):
        builder.reserved_rows(changed, "us-east-1")


def _write(directory: Path, region: str, document: dict[str, Any]) -> None:
    (directory / f"{region}.json").write_text(json.dumps(document))


def test_every_region_must_have_the_same_offer(tmp_path: Path) -> None:
    regions = {"us-east-1", "eu-west-1"}
    _write(tmp_path, "us-east-1", offer())
    with pytest.raises(ValueError, match="no offer file for eu-west-1"):
        builder.read_offers(tmp_path, regions, DATE)

    europe = offer("eu-west-1", "EU-")
    _write(tmp_path, "eu-west-1", europe)
    rows, version = builder.read_offers(tmp_path, regions, DATE)
    assert (len(rows), version) == (4, "v1")

    _write(tmp_path, "eu-west-1", europe | {"version": "v2"})
    with pytest.raises(ValueError, match="different versions"):
        builder.read_offers(tmp_path, regions, DATE)
    _write(tmp_path, "eu-west-1", europe | {"terms": {}})
    with pytest.raises(ValueError, match="no reserved capacity prices"):
        builder.read_offers(tmp_path, regions, DATE)
    with pytest.raises(ValueError, match="are dated 2026-12-11"):
        builder.read_offers(tmp_path, regions, "2026-12-11")


def test_only_dynamodb_rates_are_replaced() -> None:
    schema = gate.load_schema()
    bundled = gate.read_current(gate.RATES_DIR, schema)
    # Every DynamoDB rate and every 500th other one: the builder converts each row to
    # Python objects, which takes about 25 seconds over the whole table.
    dynamodb = pc.equal(bundled["service"], "dynamodb")
    sampled = pa.array(index % 500 == 0 for index in range(bundled.num_rows))
    current = bundled.filter(pc.or_(dynamodb, sampled))
    assert 0 < pc.sum(dynamodb).as_py() < current.num_rows
    document = json.loads(gate.PROVENANCE_PATH.read_text())
    rows = builder.reserved_rows(offer(), "us-east-1")
    table, updated = builder.with_reserved_capacity(current, document, rows, published=DATE)

    def others(source: Any) -> list[dict[str, Any]]:
        return [row for row in source.to_pylist() if row["service"] != "dynamodb"]

    assert others(table) == others(current)
    assert updated["row_count"] == table.num_rows == len(others(current)) + 2
    assert updated["provenance"]["offers"]["AmazonDynamoDB"] == DATE
    assert updated["summary"][f"{builder.SLICE}.standard"]["rows"] == 2
    notes = updated["provenance"]["curation_notes"]
    assert notes.count(builder.CURATION_NOTE) == 1
