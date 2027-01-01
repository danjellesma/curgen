#!/usr/bin/env python3
"""Add AWS's inter-region data transfer rates to a pricing artifact.

The exporter that builds ``pricing/aws_pricing.json`` does not carry these rates yet. This
script reads them from a downloaded ``AWSDataTransfer`` offer file and writes a handoff
directory (the artifact plus a manifest) that ``scripts/import_pricing.py`` validates and
imports like any other delivery. Every other price is carried over unchanged.

AWS lists every pair of regions, over 1,200 of them, but a source region charges most of its
destinations the same. ``data_transfer.inter_region_per_gb`` therefore keeps one ``default``
per source region and only the destinations that differ, which reproduces every published
rate exactly. A pair with no published rate is listed as ``unpriced`` and in
``provenance.omitted``.

The offer must be the version the artifact is already dated to, so that one offer date
describes every price taken from it. List the versions at
https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSDataTransfer/index.json

Usage:
    uv run python scripts/build_inter_region_rates.py OFFER_JSON HANDOFF_DIR
    uv run python scripts/import_pricing.py HANDOFF_DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import build_volume_tiers
from curgen.usage_types import inter_region_transfer, inter_region_transfer_type

REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
LOCK_PATH = REPO_ROOT / "pricing" / "pricing.lock.json"
OFFER = "AWSDataTransfer"
SCHEMA_VERSION = "2.6.0"
KEY = "data_transfer.inter_region_per_gb"

CURATION_NOTE = (
    " Inter-region data transfer: AWSDataTransfer AWS-Out-Bytes rows with transferType "
    "InterRegion Outbound whose two ends are both of location type AWS Region, in USD per GB, one price with no "
    "volume tiers. data_transfer.inter_region_per_gb holds, per source region, the most common "
    "rate over its destinations (ties broken by the lower value) as default and every "
    "destination that differs in exceptions, so each published rate is reproduced exactly. "
    "Destinations with no outbound row are listed in unpriced and in omitted. Every InterRegion "
    "Inbound row is zero and is not exported."
)

Rates = dict[tuple[str, str], float]


def outbound_rates(offer: dict[str, Any], regions: set[str]) -> Rates:
    """Read the published outbound rate of every pair of ``regions``.

    Args:
        offer: The parsed offer file.
        regions: Region codes to keep; both ends must be in it.

    Returns:
        ``(from_region, to_region)`` to USD per GB.

    Raises:
        ValueError: If a row is not what CURGen models: one untiered USD-per-GB price, the
            usage type :func:`inter_region_transfer` spells, and nothing charged inbound.
    """
    rates: Rates = {}
    for sku, product in offer["products"].items():
        attributes = product["attributes"]
        usage_type = attributes.get("usagetype", "")
        outbound = usage_type.endswith("-AWS-Out-Bytes")
        # Other meters (Transfer Acceleration, VPC peering, multipath) end differently or
        # carry another transferType.
        if not (outbound or usage_type.endswith("-AWS-In-Bytes")) or attributes.get(
            "transferType"
        ) != inter_region_transfer_type(outbound=outbound):
            continue
        if {attributes["fromLocationType"], attributes["toLocationType"]} != {"AWS Region"}:
            continue
        # The billed region is always the "from" side, inbound rows included.
        pair = (attributes["fromRegionCode"], attributes["toRegionCode"])
        if not regions.issuperset(pair):
            continue
        if usage_type != inter_region_transfer(*pair, outbound=outbound):
            raise ValueError(f"unexpected usage type {usage_type} for {pair}")
        prices = [
            (dim["beginRange"], dim["endRange"], dim["unit"], dim["pricePerUnit"])
            for term in offer["terms"]["OnDemand"][sku].values()
            for dim in term["priceDimensions"].values()
        ]
        if len(prices) != 1 or prices[0][:3] != ("0", "Inf", "GB") or set(prices[0][3]) != {"USD"}:
            raise ValueError(f"{usage_type}: expected one untiered USD per GB price, got {prices}")
        rate = float(prices[0][3]["USD"])
        if not outbound:
            if rate != 0:
                raise ValueError(f"{usage_type}: inbound transfer is charged ({rate})")
            continue
        if rates.setdefault(pair, rate) != rate:
            raise ValueError(f"{usage_type}: conflicting rates {rates[pair]} and {rate}")
    return rates


def compact(rates: Rates, regions: set[str]) -> dict[str, dict[str, Any]]:
    """Reduce every pair's rate to one default per source region plus its exceptions."""
    block: dict[str, dict[str, Any]] = {}
    for source in sorted(regions):
        published = {to: rates[source, to] for to in sorted(regions) if (source, to) in rates}
        if not published:
            raise ValueError(f"no outbound rates from {source}")
        counts = Counter(published.values())
        default = min(counts, key=lambda rate: (-counts[rate], rate))
        entry: dict[str, Any] = {"default": default}
        exceptions = {to: rate for to, rate in published.items() if rate != default}
        if exceptions:
            entry["exceptions"] = exceptions
        unpriced = sorted(regions - set(published) - {source})
        if unpriced:
            entry["unpriced"] = unpriced
        block[source] = entry
    return block


def with_inter_region_rates(artifact: dict[str, Any], offer: dict[str, Any]) -> dict[str, Any]:
    """Return ``artifact`` with the offer's inter-region rates and their provenance."""
    provenance = artifact["provenance"]
    published = offer["publicationDate"][:10]
    if offer["offerCode"] != OFFER or published != provenance["offers"][OFFER]:
        raise ValueError(
            f"the artifact's {OFFER} prices are dated {provenance['offers'][OFFER]}, but this is "
            f"the {offer['offerCode']} offer of {published}"
        )
    regions = set(artifact["services"]["ec2"])
    block = compact(outbound_rates(offer, regions), regions)
    omitted = {
        f"{KEY}.{source}.{to}"
        for source, entry in block.items()
        for to in entry.get("unpriced", ())
    }
    kept = {path for path in provenance["omitted"] if not path.startswith(f"{KEY}.")}
    notes = provenance["curation_notes"].replace(CURATION_NOTE, "") + CURATION_NOTE
    return {
        **artifact,
        "version": build_volume_tiers.schema_version(artifact, SCHEMA_VERSION),
        "data_transfer": {**artifact["data_transfer"], "inter_region_per_gb": block},
        "provenance": {
            **provenance,
            "omitted": sorted(kept | omitted),
            "derived": sorted({*provenance["derived"], f"{KEY}.*.default"}),
            "curation_notes": notes,
        },
    }


def script_commit() -> str:
    """The commit this script was last changed in, marked dirty if it has local changes."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args, "--", str(Path(__file__).resolve())],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    commit = git("log", "-1", "--format=%H") or "unknown"
    return f"{commit}-dirty" if git("status", "--porcelain") else commit


def origin(artifact_path: Path) -> str:
    """Say where the extended artifact came from: its own manifest, else the lock file."""
    manifest_path = artifact_path.with_name("manifest.json")
    if manifest_path.is_file():
        entry = json.loads(manifest_path.read_text())
    else:
        entry = json.loads(LOCK_PATH.read_text())["aws_pricing"]
    if entry.get("exporter_commit"):
        source = f"exporter commit {entry['exporter_commit']}, data {entry['data_snapshot']}."
        return f"{source} {entry.get('note', '')}".strip()
    return str(entry.get("note", "unknown."))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("offer", type=Path, help=f"downloaded {OFFER} offer file (index.json)")
    parser.add_argument("handoff", type=Path, help="directory to write the delivery to")
    parser.add_argument("--artifact", type=Path, default=ARTIFACT_PATH, help="artifact to extend")
    args = parser.parse_args(argv)

    base = args.artifact.read_bytes()
    offer = json.loads(args.offer.read_text())
    try:
        artifact = with_inter_region_rates(json.loads(base), offer)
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
        "exporter_commit": script_commit(),
        "data_snapshot": snapshot,
        "note": (
            f"Only {KEY} comes from this commit and snapshot: "
            f"scripts/{Path(__file__).name} built it from the {snapshot} offer. Everything else "
            f"is carried over from the file with SHA-256 {hashlib.sha256(base).hexdigest()}. "
            f"About that file: {origin(args.artifact)}"
        ),
    }
    (args.handoff / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {args.handoff}. Next: uv run python scripts/import_pricing.py {args.handoff}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
