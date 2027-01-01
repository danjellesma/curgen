#!/usr/bin/env python3
"""Add AWS's DynamoDB Standard-IA table class rates to a pricing artifact.

The exporter that builds ``pricing/aws_pricing.json`` carries only the Standard table class. This
script reads the Standard-Infrequent Access rates from a downloaded ``AmazonDynamoDB`` offer file
and writes a handoff directory (the artifact plus a manifest) that ``scripts/import_pricing.py``
validates and imports like any other delivery. Every other price is carried over unchanged.

For each region already in the artifact it adds ``services.dynamodb.<region>.standard_ia``:

- ``provisioned``: ``IA-ReadCapacityUnit-Hrs`` and ``IA-WriteCapacityUnit-Hrs``, per unit-hour;
- ``on_demand``: ``IA-ReadRequestUnits`` and ``IA-WriteRequestUnits``, per million;
- ``storage.gb_month_price``: ``IA-TimedStorage-ByteHrs``, per GB-month as published.

The offer must be the version the artifact is already dated to, so one offer date describes both
table classes. List the versions at
https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonDynamoDB/index.json

Usage:
    uv run python scripts/build_dynamodb_standard_ia.py OFFER_JSON HANDOFF_DIR
    make import-pricing SRC=HANDOFF_DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import build_volume_tiers
from curgen.usage_types import regional

OFFER = "AmazonDynamoDB"
SCHEMA_VERSION = "2.8.0"

#: What the exporter's own note says about table classes, and what is true once this has run.
_STANDARD_ONLY = "DynamoDB: Standard table class only;"
_STANDARD_KEYS = (
    "DynamoDB: provisioned, on_demand and storage are the Standard table class, and standard_ia "
    "is Standard-IA;"
)

CURATION_NOTE = (
    " DynamoDB standard_ia holds the Standard-IA table class from the AmazonDynamoDB IA- usage "
    "types: capacity units per hour, request rates multiplied by 1e6, and storage as the "
    "published GB-month price. AWS prices each in a single tier with no free allowance."
)

#: ``(group, artifact key, usage type, pricing unit, multiplier)`` for each rate.
_METERS: tuple[tuple[str, str, str, str, int], ...] = (
    (
        "provisioned",
        "read_capacity_unit_per_hour",
        "IA-ReadCapacityUnit-Hrs",
        "ReadCapacityUnit-Hrs",
        1,
    ),
    (
        "provisioned",
        "write_capacity_unit_per_hour",
        "IA-WriteCapacityUnit-Hrs",
        "WriteCapacityUnit-Hrs",
        1,
    ),
    (
        "on_demand",
        "read_request_per_million",
        "IA-ReadRequestUnits",
        "ReadRequestUnits",
        1_000_000,
    ),
    (
        "on_demand",
        "write_request_per_million",
        "IA-WriteRequestUnits",
        "WriteRequestUnits",
        1_000_000,
    ),
    ("storage", "gb_month_price", "IA-TimedStorage-ByteHrs", "GB-Mo", 1),
)


def standard_ia_rates(offer: dict[str, Any], region: str) -> dict[str, dict[str, float]]:
    """Read one region's Standard-IA rates.

    Args:
        offer: The parsed offer file.
        region: The region to read.

    Returns:
        The region's ``standard_ia`` block.

    Raises:
        ValueError: If a rate is missing, listed twice, tiered, or not in the expected unit.
    """
    rates: dict[str, dict[str, float]] = {}
    for group, key, usage_type, unit, scale in _METERS:
        name = regional(usage_type, region)
        skus = [
            sku
            for sku, product in offer["products"].items()
            if product["attributes"].get("usagetype") == name
            and product["attributes"].get("regionCode") == region
        ]
        if len(skus) != 1:
            raise ValueError(f"dynamodb.{region}: expected one {name} product, got {len(skus)}")
        tiers = build_volume_tiers._tiers(offer, skus[0], unit=unit, scale=Decimal(scale))
        if len(tiers) != 1:
            raise ValueError(f"dynamodb.{region}: {name} has {len(tiers)} tiers, expected one")
        rates.setdefault(group, {})[key] = tiers[0][2]
    return rates


def with_standard_ia(artifact: dict[str, Any], offer: dict[str, Any]) -> dict[str, Any]:
    """Return ``artifact`` with every region's Standard-IA rates and their provenance added.

    Raises:
        ValueError: If the offer is not the version the artifact is dated to, or a region has no
            usable rate.
    """
    provenance: dict[str, Any] = artifact["provenance"]
    build_volume_tiers._check_offer(offer, OFFER, provenance["offers"].get(OFFER))
    services: dict[str, Any] = artifact["services"]
    notes = str(provenance["curation_notes"]).replace(_STANDARD_ONLY, _STANDARD_KEYS)
    return {
        **artifact,
        "version": build_volume_tiers.schema_version(artifact, SCHEMA_VERSION),
        "services": {
            **services,
            "dynamodb": {
                region: {**block, "standard_ia": standard_ia_rates(offer, region)}
                for region, block in services["dynamodb"].items()
            },
        },
        "provenance": {
            **provenance,
            "curation_notes": notes.replace(CURATION_NOTE, "") + CURATION_NOTE,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("offer", type=Path, help=f"downloaded {OFFER} offer file (index.json)")
    parser.add_argument("handoff", type=Path, help="directory to write the delivery to")
    parser.add_argument(
        "--artifact",
        type=Path,
        default=build_volume_tiers.ARTIFACT_PATH,
        help="artifact to extend",
    )
    args = parser.parse_args(argv)

    base = args.artifact.read_bytes()
    offer = json.loads(args.offer.read_text())
    try:
        artifact = with_standard_ia(json.loads(base), offer)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    raw = (json.dumps(artifact, indent=2, sort_keys=True) + "\n").encode()
    args.handoff.mkdir(parents=True, exist_ok=True)
    (args.handoff / "aws_pricing.json").write_bytes(raw)
    snapshot = f"{OFFER} {offer['version']}"
    manifest = {
        "schema_version": artifact["version"],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "exporter_commit": build_volume_tiers.script_commit(Path(__file__)),
        "data_snapshot": snapshot,
        "note": (
            f"Only dynamodb.*.standard_ia comes from this commit and snapshot: "
            f"scripts/{Path(__file__).name} built it from the {snapshot} offer. Everything else "
            f"is carried over from the file with SHA-256 {hashlib.sha256(base).hexdigest()}. "
            f"About that file: {build_volume_tiers.origin(args.artifact)}"
        ),
    }
    (args.handoff / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {args.handoff}. Next: make import-pricing SRC={args.handoff}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
