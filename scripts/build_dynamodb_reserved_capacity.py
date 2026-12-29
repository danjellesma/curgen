#!/usr/bin/env python3
"""Add AWS's DynamoDB reserved capacity prices to the commitment rates.

The exporter that builds the commitment rates does not carry these prices yet. This script reads
them from downloaded regional ``AmazonDynamoDB`` offer files and writes a handoff directory (the
whole rate table, its provenance and a manifest) that ``scripts/import_commitments_pricing.py``
validates and imports like any other delivery. Every other rate is carried over unchanged.

AWS sells reserved capacity per read or write capacity unit, for an upfront fee plus an hourly
fee. The price list names that payment option ``Heavy Utilization``, except in
``ap-southeast-6``, where it is ``Partial Upfront``; both are kept as published.

The offers must be the version ``aws_pricing.json`` is dated to, so that a table's on-demand and
reserved prices come from the same day. List the regional files of a version at
https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonDynamoDB/current/region_index.json

Usage:
    uv run python scripts/build_dynamodb_reserved_capacity.py OFFER_DIR HANDOFF_DIR
    make import-commitments-pricing SRC=HANDOFF_DIR

``OFFER_DIR`` holds one ``<region>.json`` per region.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

import build_volume_tiers
import import_commitments_pricing as gate
from curgen.commitments import rate_files
from curgen.commitments.models import DYNAMODB_CAPACITY_UNITS
from curgen.usage_types import regional

REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
LOCK_PATH = REPO_ROOT / "pricing" / "pricing.lock.json"
OFFER = "AmazonDynamoDB"
SERVICE = "dynamodb"
SLICE = f"{SERVICE}.{rate_files.RI_FAMILY}"
GENERATOR_VERSION = "0.2.0"
SCHEMA_VERSION = "1.1.0"

CURATION_NOTE = (
    " DynamoDB reserved capacity is the AmazonDynamoDB Reserved terms on the provisioned "
    "ReadCapacityUnit-Hrs and WriteCapacityUnit-Hrs meters, per capacity unit, as instance types "
    "dynamodb.read and dynamodb.write; AWS sells the 3yr term in fewer regions than the 1yr term, "
    "and names the payment option Heavy Utilization everywhere except ap-southeast-6, which has "
    "Partial Upfront."
)

Row = dict[str, Any]


def reserved_rows(offer: dict[str, Any], region: str) -> list[Row]:
    """Read one region's reserved capacity prices as rate rows.

    Args:
        offer: The parsed regional offer file.
        region: The region the file is for.

    Returns:
        One row per capacity unit, term and payment option.

    Raises:
        ValueError: If a reserved term is not what CURGen models: a standard offering of a
            provisioned capacity unit with one upfront and one hourly USD price.
    """
    units = {regional(unit, region): unit for unit in DYNAMODB_CAPACITY_UNITS.values()}
    instance_types = {unit: name for name, unit in DYNAMODB_CAPACITY_UNITS.items()}
    rows: list[Row] = []
    for sku, terms in offer["terms"].get("Reserved", {}).items():
        attributes = offer["products"][sku]["attributes"]
        usage_type = attributes["usagetype"]
        unit = units.get(usage_type)
        if unit is None or attributes["regionCode"] != region:
            raise ValueError(f"{region}: unexpected reserved usage type {usage_type}")
        for term in terms.values():
            lease = term["termAttributes"]
            prices: dict[str, float] = {}
            for dimension in term["priceDimensions"].values():
                if set(dimension["pricePerUnit"]) != {"USD"} or dimension["unit"] in prices:
                    raise ValueError(f"{usage_type}: unexpected price {dimension}")
                prices[dimension["unit"]] = float(dimension["pricePerUnit"]["USD"])
            if set(prices) != {"Quantity", unit} or lease["OfferingClass"] != "standard":
                raise ValueError(f"{usage_type}: unexpected reserved term {lease} {prices}")
            instance_type = instance_types[unit]
            length = lease["LeaseContractLength"]
            rows.append(
                {
                    "commitment_family": rate_files.RI_FAMILY,
                    "service": SERVICE,
                    "region": region,
                    "offering_type": lease["OfferingClass"],
                    "lease_contract_length": length,
                    "purchase_option": lease["PurchaseOption"],
                    "instance_type": instance_type,
                    "instance_family": instance_type.partition(".")[0],
                    "usage_component": "capacity_unit",
                    "pricing_unit": unit,
                    "upfront_fee": prices["Quantity"],
                    "recurring_hourly_rate": prices[unit],
                    "effective_rate": rate_files.effective_rate(
                        prices["Quantity"], prices[unit], length
                    ),
                }
            )
    return rows


def with_reserved_capacity(
    current: pa.Table,
    document: dict[str, Any],
    rows: list[Row],
    *,
    published: str,
) -> tuple[pa.Table, dict[str, Any]]:
    """Return the rate table and provenance with the DynamoDB rows replaced by ``rows``.

    ``parquet_sha256`` still describes the old table; the caller sets it once the new one is
    written.
    """
    schema = gate.load_schema()
    kept = [row for row in current.to_pylist() if row["service"] != SERVICE]
    table = pa.Table.from_pylist([*kept, *rows], schema=gate.arrow_schema(schema))
    keys = gate.row_keys(table, gate.key_columns(schema))
    order: list[int] = sorted(range(table.num_rows), key=lambda index: keys[index])
    table = table.take(order)
    rates = [row["effective_rate"] for row in rows]
    provenance = document["provenance"]
    notes = str(provenance["curation_notes"]).replace(CURATION_NOTE, "") + CURATION_NOTE
    summary = {
        **document["summary"],
        f"{SLICE}.standard": {
            "distinct_instance_types": len({row["instance_type"] for row in rows}),
            "max_effective_rate": max(rates),
            "min_effective_rate": min(rates),
            "regions": len({row["region"] for row in rows}),
            "rows": len(rows),
        },
    }
    return table, {
        **document,
        "version": SCHEMA_VERSION,
        "row_count": table.num_rows,
        "summary": dict(sorted(summary.items())),
        "provenance": {
            **provenance,
            "curation_notes": notes,
            "exported_slices": sorted({*provenance["exported_slices"], SLICE}),
            "generator_version": GENERATOR_VERSION,
            "offers": dict(sorted({**provenance["offers"], OFFER: published}.items())),
        },
    }


def read_offers(directory: Path, regions: set[str], published: str) -> tuple[list[Row], str]:
    """Read every region's rows and the one offer version they share.

    Raises:
        ValueError: If a region has no file, no prices, or a file of another offer or date.
    """
    rows: list[Row] = []
    versions: set[str] = set()
    for region in sorted(regions):
        path = directory / f"{region}.json"
        if not path.is_file():
            raise ValueError(f"no offer file for {region} in {directory}")
        offer = json.loads(path.read_text())
        found = offer["publicationDate"][:10]
        if offer["offerCode"] != OFFER or found != published:
            raise ValueError(
                f"on-demand {OFFER} prices are dated {published}, but {path.name} is the "
                f"{offer['offerCode']} offer of {found}"
            )
        region_rows = reserved_rows(offer, region)
        if not region_rows:
            raise ValueError(f"{path.name} has no reserved capacity prices")
        rows += region_rows
        versions.add(offer["version"])
    if len(versions) != 1:
        raise ValueError(f"offer files are of different versions: {sorted(versions)}")
    return rows, versions.pop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("offers", type=Path, help=f"directory of <region>.json {OFFER} offer files")
    parser.add_argument("handoff", type=Path, help="directory to write the delivery to")
    args = parser.parse_args(argv)

    on_demand = json.loads(ARTIFACT_PATH.read_text())
    document = json.loads(gate.PROVENANCE_PATH.read_text())
    published = on_demand["provenance"]["offers"][OFFER]
    try:
        rows, version = read_offers(args.offers, set(on_demand["services"][SERVICE]), published)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    current = gate.read_current(gate.RATES_DIR, gate.load_schema())
    table, document = with_reserved_capacity(current, document, rows, published=published)

    args.handoff.mkdir(parents=True, exist_ok=True)
    parquet_path = args.handoff / gate.PARQUET_NAME
    pq.write_table(table, parquet_path, compression="zstd")
    digest = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    base = document["parquet_sha256"]
    document["parquet_sha256"] = digest
    provenance_path = args.handoff / gate.PROVENANCE_NAME
    provenance_path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")

    snapshot = f"{OFFER} {version}"
    lock = json.loads(LOCK_PATH.read_text())["aws_commitments"]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "exporter_commit": build_volume_tiers.script_commit(Path(__file__)),
        "data_snapshot": snapshot,
        "note": (
            f"Only {SLICE} comes from this commit and snapshot: scripts/{Path(__file__).name} "
            f"built it from the {snapshot} offers. Every other rate is carried over from the "
            f"table with SHA-256 {base}. About that table: {lock.get('note', 'see its commit.')}"
        ),
        "files": {
            gate.PARQUET_NAME: {
                "sha256": digest,
                "bytes": parquet_path.stat().st_size,
                "row_count": table.num_rows,
            },
        },
    }
    (args.handoff / gate.MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {args.handoff}. Next: make import-commitments-pricing SRC={args.handoff}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
