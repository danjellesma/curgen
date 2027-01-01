#!/usr/bin/env python3
"""Add AWS's monthly volume-tier rates to a pricing artifact.

The exporter that builds ``pricing/aws_pricing.json`` carries only the first paid tier of
each volume-priced meter. This script reads the later tiers from the downloaded
``AmazonApiGateway``, ``AWSDataTransfer`` and ``AmazonCloudFront`` offer files and writes a
handoff directory (the artifact plus a manifest) that ``scripts/import_pricing.py`` validates
and imports like any other delivery. Every other price is carried over unchanged.

For each region already in the artifact it adds:

- ``services.apigateway.<region>.REST.requests_per_million_above`` and
  ``.HTTP.requests_per_million_above`` (``ApiGatewayRequest``, ``ApiGatewayHttpRequest``),
  and ``.WEBSOCKET.messages_per_million_above`` (``ApiGatewayMessage``): each later tier's
  starting monthly request/message count mapped to USD per million.
- ``services.s3.<region>.data_transfer.out_per_gb_above``: the later ``DataTransfer-Out-Bytes``
  tiers, keyed by their starting monthly GB, for rows whose from location type is
  ``AWS Region`` and whose destination is ``External``. Local Zone, Wavelength Zone, Global and
  non-artifact regions are ignored.
- ``services.cloudfront.<region>.data_transfer_over_5120tb_per_gb``: the last
  ``<EDGE>-DataTransfer-Out-Bytes`` tier (starting at 5,242,880 GB), using the region's edge
  prefix from :func:`curgen.pricing._cloudfront_edge_prefix`.

It also checks each existing first tier, and every existing CloudFront data transfer tier,
against the offers and stops if they disagree.

The offers must be the versions the artifact is already dated to, so one offer date describes
every price taken from it. List the versions at
https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonApiGateway/index.json
(and likewise for AWSDataTransfer and AmazonCloudFront).

Usage:
    uv run python scripts/build_volume_tiers.py API_GATEWAY_JSON DATA_TRANSFER_JSON CLOUDFRONT_JSON HANDOFF_DIR
    uv run python scripts/import_pricing.py HANDOFF_DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from curgen.pricing import _cloudfront_edge_prefix

REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
LOCK_PATH = REPO_ROOT / "pricing" / "pricing.lock.json"
API_GATEWAY_OFFER = "AmazonApiGateway"
DATA_TRANSFER_OFFER = "AWSDataTransfer"
CLOUDFRONT_OFFER = "AmazonCloudFront"
SCHEMA_VERSION = "2.7.0"

CURATION_NOTE = (
    " Volume tiers: API Gateway requests_per_million_above and messages_per_million_above hold "
    "every AmazonApiGateway tier after the first (ApiGatewayRequest, ApiGatewayHttpRequest and "
    "ApiGatewayMessage rows), keyed by the tier's starting monthly volume and multiplied by 1e6 "
    "to USD per million; S3 data_transfer.out_per_gb_above holds every later AWSDataTransfer "
    "DataTransfer-Out-Bytes tier (from location type AWS Region, destination External; Local "
    "Zone, Wavelength Zone, Global and non-artifact regions excluded), keyed by the tier's "
    "starting monthly GB. Each existing first tier is checked against its offer. CloudFront "
    "data_transfer_over_5120tb_per_gb is the AmazonCloudFront DataTransfer-Out-Bytes tier "
    "starting at 5242880 GB (over 5 PB/month) for the region's edge geography, and the six "
    "existing data transfer tiers are checked against the offer."
)

#: ``(prefix-less usage type) -> (artifact subtype, unit)`` for API Gateway rows.
_API_GATEWAY_KINDS: dict[str, tuple[str, str]] = {
    "ApiGatewayRequest": ("REST", "Requests"),
    "ApiGatewayHttpRequest": ("HTTP", "Requests"),
    "ApiGatewayMessage": ("WEBSOCKET", "Messages"),
}

#: ``subtype -> (existing first-tier key, new later-tiers key)`` for API Gateway.
_API_GATEWAY_KEYS: dict[str, tuple[str, str]] = {
    "REST": ("requests_per_million", "requests_per_million_above"),
    "HTTP": ("requests_per_million", "requests_per_million_above"),
    "WEBSOCKET": ("messages_per_million", "messages_per_million_above"),
}

#: ``DataTransfer-Out-Bytes`` with optional region/edge prefix (``Global-`` included; filtered
#: out later because its region is not in the artifact).
_S3_USAGE_TYPE = re.compile(r"^(?:[A-Za-z0-9]+-)?DataTransfer-Out-Bytes$")

#: CloudFront tier starting GB -> artifact key for the six already-exported bands.
_CLOUDFRONT_TIERS: dict[str, str] = {
    "0": "data_transfer_first_10tb_per_gb",
    "10240": "data_transfer_next_40tb_per_gb",
    "51200": "data_transfer_next_100tb_per_gb",
    "153600": "data_transfer_next_350tb_per_gb",
    "512000": "data_transfer_next_524tb_per_gb",
    "1048576": "data_transfer_over_1024tb_per_gb",
}
_CLOUDFRONT_LAST_START = "5242880"
_CLOUDFRONT_LAST_KEY = "data_transfer_over_5120tb_per_gb"

Tier = tuple[str, str, float]


def _check_offer(offer: dict[str, Any], offer_code: str, expected_date: str | None) -> None:
    """Require ``offer`` to be the code and publication date the artifact is dated to.

    Raises:
        ValueError: If the offer code or publication date differs.
    """
    published = str(offer.get("publicationDate", ""))[:10]
    if offer.get("offerCode") != offer_code or expected_date is None or published != expected_date:
        raise ValueError(
            f"the artifact's {offer_code} prices are dated {expected_date}, but this is "
            f"the {offer.get('offerCode')} offer of {published}"
        )


def _tiers(
    offer: dict[str, Any],
    sku: str,
    *,
    unit: str,
    scale: Decimal = Decimal(1),
) -> list[Tier]:
    """Return sorted ``(beginRange, endRange, rate)`` tiers for one product's OnDemand term.

    Args:
        offer: The parsed offer file.
        sku: The product SKU to read.
        unit: The price dimension unit the meter must use.
        scale: Multiplier applied to the USD price (``1e6`` for per-million rates).

    Returns:
        One entry per tier, ordered by starting quantity; ranges are verified contiguous from
        zero to ``Inf``.

    Raises:
        ValueError: If the product has no single OnDemand term, a non-USD price, a wrong unit,
            a gap or empty range, or a non-positive rate.
    """
    terms = list(offer.get("terms", {}).get("OnDemand", {}).get(sku, {}).values())
    if len(terms) != 1:
        raise ValueError(f"{sku}: expected one OnDemand term, got {len(terms)}")
    raw = list(terms[0].get("priceDimensions", {}).values())
    if not raw:
        raise ValueError(f"{sku}: no price dimensions")

    parsed: list[tuple[int, str, str, float]] = []
    for dim in raw:
        begin = str(dim.get("beginRange", ""))
        end = str(dim.get("endRange", ""))
        if not begin.isdigit() or (end != "Inf" and not end.isdigit()):
            raise ValueError(f"{sku}: bad tier range {begin!r}-{end!r}")
        if dim.get("unit") != unit:
            raise ValueError(f"{sku}: expected unit {unit!r}, got {dim.get('unit')!r}")
        prices = dim.get("pricePerUnit")
        if not isinstance(prices, dict) or set(prices) != {"USD"}:
            raise ValueError(f"{sku}: expected one USD price, got {prices!r}")
        rate = float(Decimal(str(prices["USD"])) * scale)
        if rate <= 0:
            raise ValueError(f"{sku}: tier {begin}-{end} rate must be positive, got {rate}")
        parsed.append((int(begin), begin, end, rate))

    parsed.sort(key=lambda tier: tier[0])
    previous_end: int | None = None
    for index, (begin_value, begin, end, _rate) in enumerate(parsed):
        if index == 0 and begin_value != 0:
            raise ValueError(f"{sku}: first tier starts at {begin}, expected 0")
        if previous_end is not None and begin_value != previous_end:
            raise ValueError(f"{sku}: tier starts at {begin}, previous ended at {previous_end}")
        if end == "Inf":
            if index != len(parsed) - 1:
                raise ValueError(f"{sku}: tier {begin}-Inf is not the last tier")
            previous_end = None
        else:
            end_value = int(end)
            if end_value <= begin_value:
                raise ValueError(f"{sku}: tier {begin}-{end} is empty")
            previous_end = end_value
    if parsed[-1][2] != "Inf":
        raise ValueError(f"{sku}: last tier ends at {parsed[-1][2]}, expected Inf")
    return [(begin, end, rate) for _value, begin, end, rate in parsed]


def _above_first(tiers: list[Tier]) -> dict[str, float]:
    """Every tier after the first, keyed by its starting quantity."""
    return {begin: rate for begin, _end, rate in tiers[1:]}


def _apigateway_source_tiers(
    offer: dict[str, Any], regions: set[str]
) -> dict[tuple[str, str], list[Tier]]:
    """Extract API Gateway tiers by ``(region, subtype)`` for artifact regions."""
    found: dict[tuple[str, str], list[Tier]] = {}
    for sku, product in offer.get("products", {}).items():
        attributes = product.get("attributes", {})
        usage_type = str(attributes.get("usagetype", ""))
        kind = next((suffix for suffix in _API_GATEWAY_KINDS if usage_type.endswith(suffix)), None)
        if kind is None:
            continue
        region = str(attributes.get("regionCode", ""))
        if region not in regions:
            continue
        subtype, unit = _API_GATEWAY_KINDS[kind]
        tiers = _tiers(offer, sku, unit=unit, scale=Decimal(1_000_000))
        key = (region, subtype)
        if key in found and found[key] != tiers:
            raise ValueError(f"apigateway.{region}.{subtype}: conflicting {usage_type} tiers")
        found[key] = tiers
    return found


def apigateway_with_tiers(
    artifact: dict[str, Any], offer: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Return ``services.apigateway`` with each meter's later tiers added.

    Raises:
        ValueError: If a region or meter has no offer rows, or the artifact's existing first
            tier differs from the offer's first tier.
    """
    regions: dict[str, dict[str, Any]] = artifact["services"]["apigateway"]
    found = _apigateway_source_tiers(offer, set(regions))
    updated: dict[str, dict[str, Any]] = {}
    for region in sorted(regions):
        block = regions[region]
        new_block = dict(block)
        for subtype, (base_key, above_key) in _API_GATEWAY_KEYS.items():
            tiers = found.get((region, subtype))
            if tiers is None:
                raise ValueError(f"apigateway.{region}.{subtype}: offer has no tier rows")
            path = f"apigateway.{region}.{subtype}.{base_key}"
            existing = block.get(subtype, {}).get(base_key)
            if existing != tiers[0][2]:
                raise ValueError(
                    f"{path}: artifact first tier is {existing}, offer's first tier is {tiers[0][2]}"
                )
            new_block[subtype] = {**block[subtype], above_key: _above_first(tiers)}
        updated[region] = new_block
    return updated


def _s3_source_tiers(offer: dict[str, Any], regions: set[str]) -> dict[str, list[Tier]]:
    """Extract S3 internet egress tiers by region from AWSDataTransfer."""
    found: dict[str, list[Tier]] = {}
    for sku, product in offer.get("products", {}).items():
        attributes = product.get("attributes", {})
        usage_type = str(attributes.get("usagetype", ""))
        if not _S3_USAGE_TYPE.fullmatch(usage_type):
            continue
        if (
            attributes.get("fromLocationType") != "AWS Region"
            or attributes.get("toLocation") != "External"
        ):
            continue
        region = str(attributes.get("fromRegionCode", ""))
        if region not in regions:
            continue
        tiers = _tiers(offer, sku, unit="GB")
        if region in found and found[region] != tiers:
            raise ValueError(f"s3.{region}.data_transfer: conflicting {usage_type} tiers")
        found[region] = tiers
    return found


def s3_with_tiers(artifact: dict[str, Any], offer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return ``services.s3`` with ``data_transfer.out_per_gb_above`` added.

    Raises:
        ValueError: If a region has no offer row, or the artifact's existing first tier
            differs from the offer's first tier.
    """
    regions: dict[str, dict[str, Any]] = artifact["services"]["s3"]
    found = _s3_source_tiers(offer, set(regions))
    updated: dict[str, dict[str, Any]] = {}
    for region in sorted(regions):
        block = regions[region]
        tiers = found.get(region)
        if tiers is None:
            raise ValueError(f"s3.{region}.data_transfer: offer has no DataTransfer-Out-Bytes row")
        path = f"s3.{region}.data_transfer.out_per_gb"
        existing = block.get("data_transfer", {}).get("out_per_gb")
        if existing != tiers[0][2]:
            raise ValueError(
                f"{path}: artifact first tier is {existing}, offer's first tier is {tiers[0][2]}"
            )
        updated[region] = {
            **block,
            "data_transfer": {**block["data_transfer"], "out_per_gb_above": _above_first(tiers)},
        }
    return updated


def _cloudfront_source_tiers(offer: dict[str, Any], prefixes: set[str]) -> dict[str, list[Tier]]:
    """Extract CloudFront data transfer tiers by edge prefix."""
    expected = {f"{prefix}-DataTransfer-Out-Bytes": prefix for prefix in prefixes}
    found: dict[str, list[Tier]] = {}
    for sku, product in offer.get("products", {}).items():
        attributes = product.get("attributes", {})
        prefix = expected.get(str(attributes.get("usagetype", "")))
        if prefix is None:
            continue
        tiers = _tiers(offer, sku, unit="GB")
        if prefix in found and found[prefix] != tiers:
            raise ValueError(f"cloudfront.{prefix}: conflicting DataTransfer-Out-Bytes tiers")
        found[prefix] = tiers
    return found


def cloudfront_with_tiers(
    artifact: dict[str, Any], offer: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Return ``services.cloudfront`` with the over-5-PB tier added.

    Checks every already-exported data transfer tier against the offer before adding the last.

    Raises:
        ValueError: If a region's edge geography has no offer row, a tier is missing or has an
            unexpected starting quantity, or an existing artifact tier differs from the offer.
    """
    regions: dict[str, dict[str, Any]] = artifact["services"]["cloudfront"]
    prefixes = {region: _cloudfront_edge_prefix(region) for region in regions}
    found = _cloudfront_source_tiers(offer, set(prefixes.values()))
    updated: dict[str, dict[str, Any]] = {}
    for region in sorted(regions):
        block = regions[region]
        prefix = prefixes[region]
        tiers = found.get(prefix)
        if tiers is None:
            raise ValueError(
                f"cloudfront.{region}: offer has no {prefix}-DataTransfer-Out-Bytes row"
            )
        rates = {begin: rate for begin, _end, rate in tiers}
        expected_starts = set(_CLOUDFRONT_TIERS) | {_CLOUDFRONT_LAST_START}
        if set(rates) != expected_starts:
            raise ValueError(
                f"cloudfront.{region}: expected tiers starting at {sorted(expected_starts)}, "
                f"offer has {sorted(rates)}"
            )
        new_block = dict(block)
        for start, key in _CLOUDFRONT_TIERS.items():
            rate = rates[start]
            existing = block.get(key)
            if existing != rate:
                label = "first tier" if key == "data_transfer_first_10tb_per_gb" else "tier"
                raise ValueError(
                    f"cloudfront.{region}.{key}: artifact {label} is {existing}, offer's is {rate}"
                )
        new_block[_CLOUDFRONT_LAST_KEY] = rates[_CLOUDFRONT_LAST_START]
        updated[region] = new_block
    return updated


def with_volume_tiers(
    artifact: dict[str, Any],
    apigateway_offer: dict[str, Any],
    data_transfer_offer: dict[str, Any],
    cloudfront_offer: dict[str, Any],
) -> dict[str, Any]:
    """Return ``artifact`` with the offers' later volume tiers and their provenance added.

    Raises:
        ValueError: If any offer is not the version the artifact is dated to, or its data
            disagrees with the artifact's existing tiers.
    """
    provenance: dict[str, Any] = artifact["provenance"]
    offers: dict[str, Any] = provenance.get("offers", {})
    _check_offer(apigateway_offer, API_GATEWAY_OFFER, offers.get(API_GATEWAY_OFFER))
    _check_offer(data_transfer_offer, DATA_TRANSFER_OFFER, offers.get(DATA_TRANSFER_OFFER))
    _check_offer(cloudfront_offer, CLOUDFRONT_OFFER, offers.get(CLOUDFRONT_OFFER))
    services: dict[str, Any] = artifact["services"]
    notes = str(provenance.get("curation_notes", "")).replace(CURATION_NOTE, "") + CURATION_NOTE
    return {
        **artifact,
        "version": schema_version(artifact, SCHEMA_VERSION),
        "services": {
            **services,
            "apigateway": apigateway_with_tiers(artifact, apigateway_offer),
            "s3": s3_with_tiers(artifact, data_transfer_offer),
            "cloudfront": cloudfront_with_tiers(artifact, cloudfront_offer),
        },
        "provenance": {**provenance, "curation_notes": notes},
    }


def schema_version(artifact: dict[str, Any], minimum: str) -> str:
    """The artifact's schema version, raised to ``minimum`` if it is older.

    A delivery can already be newer than the version a script's own keys arrived in.
    """
    return max(str(artifact["version"]), minimum, key=lambda v: tuple(map(int, v.split("."))))


def script_commit(script: Path = Path(__file__)) -> str:
    """The commit ``script`` was last changed in, marked dirty if it has local changes.

    An untracked script has no commit history yet, so it reports HEAD; tracked local edits
    still mark the commit dirty.
    """

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args, "--", str(script.resolve())],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    commit = git("log", "-1", "--format=%H") or git("rev-parse", "HEAD") or "unknown"
    dirty = git("status", "--porcelain", "--untracked-files=no")
    return f"{commit}-dirty" if dirty else commit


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
    parser.add_argument(
        "apigateway", type=Path, help=f"downloaded {API_GATEWAY_OFFER} offer file (index.json)"
    )
    parser.add_argument(
        "data_transfer", type=Path, help=f"downloaded {DATA_TRANSFER_OFFER} offer file (index.json)"
    )
    parser.add_argument(
        "cloudfront", type=Path, help=f"downloaded {CLOUDFRONT_OFFER} offer file (index.json)"
    )
    parser.add_argument("handoff", type=Path, help="directory to write the delivery to")
    parser.add_argument("--artifact", type=Path, default=ARTIFACT_PATH, help="artifact to extend")
    args = parser.parse_args(argv)

    base = args.artifact.read_bytes()
    apigateway_offer = json.loads(args.apigateway.read_text())
    data_transfer_offer = json.loads(args.data_transfer.read_text())
    cloudfront_offer = json.loads(args.cloudfront.read_text())
    try:
        artifact = with_volume_tiers(
            json.loads(base), apigateway_offer, data_transfer_offer, cloudfront_offer
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    raw = (json.dumps(artifact, indent=2, sort_keys=True) + "\n").encode()
    args.handoff.mkdir(parents=True, exist_ok=True)
    (args.handoff / "aws_pricing.json").write_bytes(raw)
    snapshot = ", ".join(
        f"{code} {offer['version']}"
        for code, offer in (
            (API_GATEWAY_OFFER, apigateway_offer),
            (DATA_TRANSFER_OFFER, data_transfer_offer),
            (CLOUDFRONT_OFFER, cloudfront_offer),
        )
    )
    manifest = {
        "schema_version": artifact["version"],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "exporter_commit": script_commit(),
        "data_snapshot": snapshot,
        "note": (
            "Only the API Gateway request/message tiers above the first, S3 "
            "data_transfer.out_per_gb_above and CloudFront data_transfer_over_5120tb_per_gb "
            f"come from this commit and snapshot: scripts/{Path(__file__).name} built them from "
            f"the {snapshot} offers. Everything else is carried over from the file with SHA-256 "
            f"{hashlib.sha256(base).hexdigest()}. About that file: {origin(args.artifact)}"
        ),
    }
    (args.handoff / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {args.handoff}. Next: uv run python scripts/import_pricing.py {args.handoff}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
