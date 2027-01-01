#!/usr/bin/env python3
"""Build the AWS Price List usage-type-name fixture for CUR conformance tests.

Reads the us-east-1 on-demand price list CSVs for the services CURGen emits usage types for
and writes a compact JSON index of the usage types CURGen can produce, together with the
sorted ``[operation, unit, product family, serviceCode]`` rows each usage type has in the
offer.

Instance-sized usage types are recorded as templates (for example ``BoxUsage:{type}``)
whose instances share identical entry lists. Usage types that arrive through a regular
expression (inter-region transfer and RDS Extended Support) are recorded as plain
``usage_types`` keys. Both ``usage_types`` and ``patterns`` are always present for every
service, even when empty.

AmazonCloudFront and AmazonBedrock are deliberately excluded: CloudFront's usage types are
global edge-geography names rather than region names, and Bedrock's are model-specific token
rows; the conformance test excludes both.

By default the script downloads each service's current us-east-1 offer CSV from AWS. Pass
``--source-dir`` to read already-downloaded ``<Service>.csv`` files instead.

Usage:
    uv run python scripts/build_price_list_names.py
    uv run python scripts/build_price_list_names.py --source-dir /tmp/pl --output tests/fixtures/aws_price_list_names.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, TypedDict

from curgen.usage_types import REGION_PREFIX

REPO_ROOT = Path(__file__).resolve().parents[1]
PRICING_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
DEFAULT_OUTPUT = REPO_ROOT / "tests" / "fixtures" / "aws_price_list_names.json"
OFFER_URL = (
    "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/us-east-1/index.csv"
)

#: Services whose us-east-1 on-demand rows CURGen can emit. CloudFront and Bedrock are
#: excluded because CloudFront prices by global edge geography and Bedrock by model-specific
#: token rows.
SERVICES: tuple[str, ...] = (
    "AmazonEC2",
    "AmazonRDS",
    "AmazonElastiCache",
    "AmazonES",
    "AmazonRedshift",
    "AmazonDynamoDB",
    "AWSELB",
    "AWSLambda",
    "AmazonECS",
    "AmazonEKS",
    "AmazonS3",
    "AWSQueueService",
    "AmazonSNS",
    "AmazonCloudWatch",
    "awskms",
    "AmazonApiGateway",
    "AWSSecretsManager",
    "AmazonSageMaker",
    "AmazonAthena",
    "AWSGlue",
    "AWSDataTransfer",
    "AmazonVPC",
)

Entry = tuple[str, str, str, str]
JsonObject = dict[str, Any]


class PatternJson(TypedDict):
    """One set of template instances sharing identical offer entry rows."""

    template: str
    instances: list[str]
    entries: list[list[str]]


class ServiceJson(TypedDict):
    """Usage types and instance patterns for one AWS service offer."""

    usage_types: dict[str, list[list[str]]]
    patterns: list[PatternJson]


class FixtureJson(TypedDict):
    """Top-level fixture document."""

    services: dict[str, ServiceJson]


_RDS_FULL_XLARGE_FAMILIES: frozenset[str] = frozenset(
    {"m1", "m2", "m3", "m4", "r3", "r4", "t2", "t4g", "x2g"}
)
_RDS_FULL_XLARGE_CLASSES: frozenset[str] = frozenset({"db.x1e.xlarge"})

_INTER_REGION_USAGE_TYPE = re.compile(r"^([A-Z0-9]+)-([A-Z0-9]+)-AWS-(In|Out)-Bytes$")
_RDS_EXTENDED_SUPPORT_USAGE_TYPE = re.compile(
    r"^ExtendedSupport:(?:Yr1-Yr2|Yr3):(?:MySQL\d+(?:\.\d+)?|PostgreSQL\d+)$"
)

_REGION_PREFIXES: frozenset[str] = frozenset((set(REGION_PREFIX.values()) - {""}) | {"USE1"})

_INTER_REGION_SERVICES: frozenset[str] = frozenset({"AmazonEC2", "AWSDataTransfer"})

_EC2_EXACT_USAGE_TYPES: frozenset[str] = frozenset(
    {"EBS:VolumeUsage", "NatGateway-Hours", "NatGateway-Bytes", "DataTransfer-Regional-Bytes"}
    | {f"EBS:VolumeUsage.{suffix}" for suffix in ("gp2", "gp3", "piops", "io2", "st1", "sc1")}
    | {f"EBS:VolumeP-IOPS.{suffix}" for suffix in ("gp3", "piops", "io2")}
    | {"EBS:VolumeP-Throughput.gp3"}
)

_EXACT_USAGE_TYPES: dict[str, frozenset[str]] = {
    "AmazonEC2": _EC2_EXACT_USAGE_TYPES,
    "AmazonRDS": frozenset(
        {
            "RDS:GP2-Storage",
            "RDS:GP3-Storage",
            "RDS:PIOPS-Storage",
            "RDS:PIOPS-Storage-IO2",
            "RDS:Multi-AZ-GP2-Storage",
            "RDS:Multi-AZ-GP3-Storage",
            "RDS:Multi-AZ-PIOPS-Storage",
            "RDS:Multi-AZ-PIOPS-Storage-IO2",
            "RDS:GP3-PIOPS",
            "RDS:PIOPS",
            "RDS:IO2-PIOPS",
            "RDS:Multi-AZ-GP3-PIOPS",
            "RDS:Multi-AZ-PIOPS",
            "RDS:Multi-AZ-IO2-PIOPS",
            "RDS:ChargedBackupUsage",
        }
    ),
    "AmazonES": frozenset(
        {
            "ES:GP2-Storage",
            "ES:GP3-Storage",
            "ES:PIOPS-Storage",
            "ES:Magnetic-Storage",
        }
    ),
    "AmazonDynamoDB": frozenset(
        {
            "ReadCapacityUnit-Hrs",
            "WriteCapacityUnit-Hrs",
            "ReadRequestUnits",
            "WriteRequestUnits",
            "TimedStorage-ByteHrs",
            "IA-ReadCapacityUnit-Hrs",
            "IA-WriteCapacityUnit-Hrs",
            "IA-ReadRequestUnits",
            "IA-WriteRequestUnits",
            "IA-TimedStorage-ByteHrs",
        }
    ),
    "AWSELB": frozenset({"LoadBalancerUsage", "LCUUsage"}),
    "AWSLambda": frozenset({"Request", "Lambda-GB-Second"}),
    "AmazonECS": frozenset({"USE1-Fargate-vCPU-Hours:perCPU", "USE1-Fargate-GB-Hours"}),
    "AmazonEKS": frozenset(
        {"USE1-AmazonEKS-Hours:perCluster", "USE1-AmazonEKS-Hours:extendedSupport"}
    ),
    "AmazonS3": frozenset(
        {
            "TimedStorage-ByteHrs",
            "TimedStorage-SIA-ByteHrs",
            "TimedStorage-ZIA-ByteHrs",
            "TimedStorage-GlacierByteHrs",
            "TimedStorage-GIR-ByteHrs",
            "TimedStorage-INT-FA-ByteHrs",
            "TimedStorage-INT-IA-ByteHrs",
            "TimedStorage-INT-AIA-ByteHrs",
            "TimedStorage-INT-AA-ByteHrs",
            "TimedStorage-INT-DAA-ByteHrs",
            "Monitoring-Automation-INT",
            "Retrieval-SIA",
            "Retrieval-ZIA",
            "Retrieval-GIR",
            "Standard-Retrieval-Bytes",
            "Bulk-Retrieval-Bytes",
            "EarlyDelete-SIA",
            "EarlyDelete-ZIA",
            "EarlyDelete-GIR",
            "EarlyDelete-ByteHrs",
            "Requests-Tier1",
            "Requests-Tier2",
            "Requests-Tier3",
            "Requests-Tier4",
            "DataTransfer-Out-Bytes",
        }
    ),
    "AWSQueueService": frozenset({"Requests-RBP", "Requests-FIFO-RBP"}),
    "AmazonSNS": frozenset({"Requests-Tier1", "F-Request-Tier1"}),
    "AmazonCloudWatch": frozenset({"TimedStorage-ByteHrs", "DataProcessing-Bytes"}),
    "awskms": frozenset(
        {
            "us-east-1-KMS-Keys",
            "us-east-1-KMS-Requests",
            "us-east-1-KMS-Requests-Asymmetric",
        }
    ),
    "AmazonApiGateway": frozenset(
        {
            "USE1-ApiGatewayRequest",
            "USE1-ApiGatewayHttpRequest",
            "USE1-ApiGatewayMessage",
            "USE1-ApiGatewayMinute",
        }
    ),
    "AWSSecretsManager": frozenset(
        {"USE1-AWSSecretsManager-Secrets", "USE1-AWSSecretsManagerAPIRequest"}
    ),
    "AmazonAthena": frozenset({"USE1-DataScannedInTB", "USE1-ReservedCapacityInDPUHours"}),
    "AWSGlue": frozenset(
        {
            "USE1-ETL-DPU-Hour",
            "USE1-ETL-Flex-DPU-Hour",
            "USE1-Crawler-DPU-Hour",
            "USE1-Catalog-Storage",
            "USE1-Catalog-Request",
        }
    ),
    "AWSDataTransfer": frozenset({"DataTransfer-Out-Bytes", "DataTransfer-Regional-Bytes"}),
    "AmazonVPC": frozenset(
        {
            "USE1-PublicIPv4:InUseAddress",
            "USE1-PublicIPv4:IdleAddress",
            "USE1-VpcEndpoint-Hours",
            "USE1-VpcEndpoint-Bytes",
            "USE1-TransitGateway-Hours",
            "USE1-TransitGateway-Bytes",
        }
    ),
}


def _load_json_object(path: Path) -> JsonObject:
    """Read a JSON object from ``path``."""
    data: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return {str(key): value for key, value in data.items()}


def _pricing_node(pricing: JsonObject, *path: str) -> JsonObject:
    """Follow ``path`` through the pricing artifact and require a JSON object."""
    node: object = pricing
    label = "/".join(path)
    for key in path:
        if not isinstance(node, dict) or key not in node:
            raise ValueError(f"pricing artifact is missing {label}")
        node = node[key]
    if not isinstance(node, dict):
        raise ValueError(f"pricing artifact has a non-object at {label}")
    return {str(key): value for key, value in node.items()}


def _pricing_keys(pricing: JsonObject, *path: str) -> set[str]:
    """Return the keys of the JSON object at ``path`` in the pricing artifact."""
    return set(_pricing_node(pricing, *path))


def _rds_usage_class(db_instance_class: str) -> str:
    """Return AWS's RDS usage-type spelling of a DB instance class."""
    if db_instance_class in _RDS_FULL_XLARGE_CLASSES:
        return db_instance_class
    if not db_instance_class.endswith("xlarge"):
        return db_instance_class
    family = db_instance_class.rpartition(".")[0].rpartition(".")[2]
    if family in _RDS_FULL_XLARGE_FAMILIES:
        return db_instance_class
    return f"{db_instance_class[: -len('xlarge')]}xl"


def _candidate_templates(pricing: JsonObject) -> dict[str, dict[str, set[str]]]:
    """Return ``service -> template -> instance spellings`` from the pricing artifact."""
    ec2_types = _pricing_keys(pricing, "services", "ec2", "us-east-1")
    elasticache_types = _pricing_keys(
        pricing, "services", "elasticache", "us-east-1", "redis"
    ) | _pricing_keys(pricing, "services", "elasticache", "us-east-1", "memcached")
    opensearch_types = {
        instance.removesuffix(".search")
        for instance in _pricing_keys(pricing, "services", "opensearch", "us-east-1", "instance")
    }
    redshift_types = _pricing_keys(pricing, "services", "redshift", "us-east-1", "on_demand")

    sagemaker_types = _pricing_keys(pricing, "services", "sagemaker", "us-east-1")

    rds_engines = _pricing_node(pricing, "services", "rds", "us-east-1")
    rds_classes: set[str] = set()
    for engine in rds_engines:
        if engine in {"storage", "extended_support"}:
            continue
        rds_classes.update(
            _rds_usage_class(db_class)
            for db_class in _pricing_node(pricing, "services", "rds", "us-east-1", engine)
        )

    return {
        "AmazonEC2": {
            "BoxUsage:{type}": ec2_types,
            "SpotUsage:{type}": ec2_types,
        },
        "AmazonRDS": {
            "InstanceUsage:{type}": rds_classes,
            "Multi-AZUsage:{type}": rds_classes,
        },
        "AmazonElastiCache": {"NodeUsage:{type}": elasticache_types},
        "AmazonES": {"ESInstance:{type}": opensearch_types},
        "AmazonRedshift": {"Node:{type}": redshift_types},
        "AmazonSageMaker": {
            f"USE1-{use}:{{type}}": sagemaker_types
            for use in ("Host", "Notebk", "Train", "Processing", "Tsform")
        },
    }


def _cell(row: Mapping[Any, Any], key: str) -> str:
    """Return a CSV cell as a string, treating missing and empty cells as ``""``."""
    value = row.get(key)
    return "" if value is None else str(value)


def _select_rows(lines: Iterable[str], label: str) -> dict[str, set[Entry]]:
    """Group OnDemand offer rows by usage type, skipping metadata lines."""
    iterator = iter(lines)
    header: list[str] | None = None
    for line in iterator:
        first = next(csv.reader([line]), [])
        if first and first[0] == "SKU":
            header = first
            break
    if header is None:
        raise ValueError(f"{label}: no header row starting with SKU")

    by_type: dict[str, set[Entry]] = {}
    for row in csv.DictReader(iterator, fieldnames=header):
        if _cell(row, "TermType") != "OnDemand":
            continue
        usage_type = _cell(row, "usageType")
        entry: Entry = (
            _cell(row, "operation"),
            _cell(row, "Unit"),
            _cell(row, "Product Family"),
            _cell(row, "serviceCode"),
        )
        by_type.setdefault(usage_type, set()).add(entry)
    return by_type


def _read_offer_csv(service: str, source_dir: Path | None) -> dict[str, set[Entry]]:
    """Read one service's offer CSV from disk or download the current AWS offer."""
    if source_dir is not None:
        path = source_dir / f"{service}.csv"
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return _select_rows(handle, str(path))
    url = OFFER_URL.format(service=service)
    with urllib.request.urlopen(url, timeout=120) as response:
        text = response.read().decode("utf-8-sig")
    return _select_rows(text.splitlines(keepends=True), url)


def _matches_extra_pattern(service: str, usage_type: str, region_prefixes: frozenset[str]) -> bool:
    """Match the inter-region and RDS Extended Support usage-type regular expressions."""
    if service in _INTER_REGION_SERVICES:
        match = _INTER_REGION_USAGE_TYPE.fullmatch(usage_type)
        if (
            match is not None
            and match.group(1) in region_prefixes
            and match.group(2) in region_prefixes
        ):
            return True
    return (
        service == "AmazonRDS"
        and _RDS_EXTENDED_SUPPORT_USAGE_TYPE.fullmatch(usage_type) is not None
    )


def _entries_json(entries: Iterable[Entry]) -> list[list[str]]:
    """Return sorted unique entries as JSON lists."""
    return [list(entry) for entry in sorted(entries)]


def _build_service(
    service: str,
    rows: dict[str, set[Entry]],
    templates: dict[str, set[str]],
    exact: frozenset[str],
    region_prefixes: frozenset[str],
) -> ServiceJson:
    """Build the usage-type and pattern blocks for one service."""
    usage_types: dict[str, list[list[str]]] = {}
    for usage_type in sorted(rows):
        if usage_type in exact or _matches_extra_pattern(service, usage_type, region_prefixes):
            usage_types[usage_type] = _entries_json(rows[usage_type])

    pattern_records: list[tuple[str, list[str], list[list[str]]]] = []
    for template, candidates in sorted(templates.items()):
        groups: dict[tuple[Entry, ...], list[str]] = {}
        for instance in sorted(candidates):
            entries = rows.get(template.format(type=instance))
            if entries is None:
                continue
            groups.setdefault(tuple(sorted(entries)), []).append(instance)
        for group_entries, instances in groups.items():
            pattern_records.append((template, instances, _entries_json(group_entries)))
    pattern_records.sort(key=lambda record: (record[0], record[1]))
    patterns: list[PatternJson] = [
        {"template": template, "instances": instances, "entries": entries}
        for template, instances, entries in pattern_records
    ]
    return {"usage_types": usage_types, "patterns": patterns}


def build_fixture(source_dir: Path | None, *, pricing_path: Path = PRICING_PATH) -> FixtureJson:
    """Build the fixture from offer CSVs under ``source_dir`` or AWS's current offers."""
    pricing = _load_json_object(pricing_path)
    templates = _candidate_templates(pricing)
    services: dict[str, ServiceJson] = {}
    for service in SERVICES:
        rows = _read_offer_csv(service, source_dir)
        services[service] = _build_service(
            service,
            rows,
            templates.get(service, {}),
            _EXACT_USAGE_TYPES.get(service, frozenset()),
            _REGION_PREFIXES,
        )
    return {"services": services}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="directory of downloaded <Service>.csv offer files (default: download from AWS)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="path to write the fixture JSON to (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    fixture = build_fixture(args.source_dir)
    raw = (json.dumps(fixture, sort_keys=True, separators=(",", ":")) + "\n").encode()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(raw)

    services = fixture["services"]
    usage_type_count = sum(len(service["usage_types"]) for service in services.values())
    pattern_count = sum(len(service["patterns"]) for service in services.values())
    pattern_instance_count = sum(
        len(pattern["instances"])
        for service in services.values()
        for pattern in service["patterns"]
    )
    print(
        f"Wrote {args.output} ({len(raw)} bytes): {len(services)} services, "
        f"{usage_type_count} usage types, {pattern_count} patterns "
        f"covering {pattern_instance_count} instances"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
