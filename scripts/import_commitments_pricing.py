#!/usr/bin/env python3
"""Validate a commitment pricing handoff and import it into ``pricing/``.

CURGen does not fetch commitment prices itself. A separate exporter builds the pair

- ``aws_commitments.parquet`` — Reserved Instance and Savings Plan list rates,
- ``aws_commitments_provenance.json`` — a reviewable sidecar describing where they came from,

from the public AWS Price List offer files, in the layout ``pricing/aws_commitments.schema.json``
defines, and drops them in a handoff directory together with a private ``manifest.json``. This
script is the gate between that directory and the repository. It:

1. checks the Parquet file against ``manifest.json`` when one is present, and always checks the
   provenance's ``parquet_sha256`` and ``row_count`` against the Parquet file itself;
2. validates the provenance document against ``pricing/aws_commitments.schema.json`` (JSON Schema);
3. checks the Parquet schema: the exact 18 column names, their order and Arrow types, which
   columns may be NULL, and the allowed values for every enum, pattern and bound column;
4. checks the natural primary key: no duplicate key and rows in ascending key order;
5. checks the Reserved Instance payment-option invariants and the amortized ``effective_rate``
   formula (``1yr`` is 8760 hours, ``3yr`` is 26280);
6. checks the Savings Plan invariants: NULL fees, positive effective rate;
7. scans the provenance text and every string column of the Parquet table for content that must
   not be published (local paths, internal file names, and every pattern in ``--denylist``);
8. refuses a handoff that drops an ``exported_slices`` entry or a region inside a slice the
   current artifact has, and any single rate that disappears or moves by more than 10% unless it
   is accepted with ``--allow-removed`` / ``--allow-price-change``;
9. only then writes the rates to ``pricing/commitments/*.csv``, reads them back to prove that no
   value changed, and copies the provenance into ``pricing/``
   (unless ``--check-only``) and records them in ``pricing/pricing.lock.json``.

The manifest is never copied, but an import needs one: its exporter commit and data snapshot go
into the lock file.

Usage:
    uv run python scripts/import_commitments_pricing.py HANDOFF_DIR
    uv run python scripts/import_commitments_pricing.py HANDOFF_DIR --check-only
    make import-commitments-pricing SRC=HANDOFF_DIR

After a successful import, run ``make all`` and commit the changed files in
``pricing/`` together.

Requires network access: no. Requires AWS credentials: no.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

import pricing_audit
from curgen.commitments import rate_files

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "pricing" / "aws_commitments.schema.json"
RATES_DIR = REPO_ROOT / "pricing" / "commitments"
PROVENANCE_PATH = REPO_ROOT / "pricing" / "aws_commitments_provenance.json"
DEFAULT_DENYLIST = REPO_ROOT / ".private-denylist"
PARQUET_NAME = "aws_commitments.parquet"
PROVENANCE_NAME = "aws_commitments_provenance.json"
MANIFEST_NAME = "manifest.json"

#: Content that must never ship in a public artifact, whatever the denylist says.
BUILTIN_FORBIDDEN = (
    r"/(Users|home)/",  # macOS and Linux home directories
    r"[A-Za-z]:\\\\",
    r"\b[\w-]+\.csv\b",
)

SP_FAMILY = "savings_plan"

#: Allowed amortization drift, wide enough for the exporter's 10-decimal rounding.
RATE_TOLERANCE = 1e-6

#: Map the schema's Arrow type names to the types the Parquet file must carry.
ARROW_TYPES: dict[str, pa.DataType] = {
    "string": pa.string(),
    "double": pa.float64(),
}

_COALESCE_RE = re.compile(r"^coalesce\(\s*([a-z_]+)\s*,\s*''\s*\)$", re.IGNORECASE)

#: Columns quoted in a row-level rejection, so the reviewer can find the offering.
_ROW_CONTEXT = (
    "region",
    "offering_type",
    "lease_contract_length",
    "purchase_option",
    "instance_type",
    "engine",
    "deployment_option",
    "usage_component",
)


@dataclass
class Report:
    """Errors fail the import; notes are printed for the reviewer."""

    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    accepted: dict[str, list[str]] = field(default_factory=dict)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def note(self, message: str) -> None:
        self.notes.append(message)


# --------------------------------------------------------------------------- schema helpers


def load_schema(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    """Load the commitments pricing schema."""
    schema: dict[str, Any] = json.loads(path.read_text())
    return schema


def column_specs(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The ordered Parquet column declarations."""
    specs: list[dict[str, Any]] = schema["parquet_columns"]
    return specs


def arrow_schema(schema: dict[str, Any]) -> pa.Schema:
    """The Arrow schema a conforming Parquet file must carry."""
    return pa.schema(
        [
            pa.field(
                spec["name"],
                ARROW_TYPES[spec["type"]],
                nullable=bool(spec["nullable"]),
            )
            for spec in column_specs(schema)
        ]
    )


def key_columns(schema: dict[str, Any]) -> list[tuple[str, str | None]]:
    """Parse ``natural_primary_key`` into ``(column, NULL fill)`` pairs."""
    columns: list[tuple[str, str | None]] = []
    for expression in schema["natural_primary_key"]:
        match = _COALESCE_RE.match(expression)
        columns.append((match.group(1), "") if match else (expression.strip(), None))
    return columns


def schema_conforms(table: pa.Table, schema: dict[str, Any]) -> bool:
    """Whether column names, order, Arrow types and nullability all match the contract."""
    expected = arrow_schema(schema)
    if table.schema.names != expected.names:
        return False
    for expected_field in expected:
        field_ = table.schema.field(expected_field.name)
        if not field_.type.equals(expected_field.type):
            return False
        if field_.nullable != expected_field.nullable:
            return False
    return True


def row_keys(table: pa.Table, keys: list[tuple[str, str | None]]) -> list[tuple[Any, ...]]:
    """The natural primary key of every row, with nullable parts filled as declared."""
    values = [table.column(name).to_pylist() for name, _fill in keys]
    fills = [fill for _name, fill in keys]
    return [
        tuple(fill if value is None else value for value, fill in zip(row, fills, strict=True))
        for row in zip(*values, strict=True)
    ]


def read_current(directory: Path, schema: dict[str, Any]) -> pa.Table:
    """Read committed rate files back as the table a delivery carries, in key order."""
    rows = [row for path in sorted(directory.glob("*.csv")) for row in rate_files.read_rates(path)]
    table = pa.Table.from_pylist(rows, schema=arrow_schema(schema))
    keys = [name for name, _fill in key_columns(schema)]
    columns: list[Any] = [pc.fill_null(table.column(name), pa.scalar("")) for name in keys]
    filled = pa.table(columns, names=keys)
    order = pc.sort_indices(filled, sort_keys=[(name, "ascending") for name in keys])
    return table.take(order)


# --------------------------------------------------------------------------- checks


def check_provenance_schema(
    provenance: dict[str, Any], schema: dict[str, Any], report: Report
) -> None:
    """Validate the provenance document against the JSON Schema in the contract file."""
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(
        validator.iter_errors(provenance), key=lambda e: list(map(str, e.absolute_path))
    )
    for err in errors[:50]:
        where = ".".join(str(p) for p in err.absolute_path) or "<root>"
        report.error(f"provenance schema: {where}: {err.message}")
    if len(errors) > 50:
        report.error(f"provenance schema: ... and {len(errors) - 50} more")


def check_parquet_schema(table: pa.Table, schema: dict[str, Any], report: Report) -> None:
    """Column names, order, Arrow types and nullability must match the contract exactly."""
    expected = arrow_schema(schema)
    if table.schema.names != expected.names:
        report.error(
            "parquet schema: column names or order differ from the contract; expected "
            f"{expected.names}, found {table.schema.names}"
        )
    for spec in column_specs(schema):
        name = spec["name"]
        if name not in table.schema.names:
            continue
        field_ = table.schema.field(name)
        expected_field = expected.field(name)
        if not field_.type.equals(expected_field.type):
            report.error(
                f"parquet schema: {name} has type {field_.type}, the contract requires "
                f"{expected_field.type}"
            )
        if field_.nullable != expected_field.nullable:
            report.error(
                f"parquet schema: {name} is nullable={field_.nullable}, the contract requires "
                f"nullable={expected_field.nullable}"
            )
        if not expected_field.nullable:
            nulls = table.column(name).null_count
            if nulls:
                report.error(
                    f"parquet schema: {name} has {nulls} NULL value(s) but the contract marks "
                    "it non-nullable"
                )


def check_column_values(table: pa.Table, schema: dict[str, Any], report: Report) -> None:
    """Every value respects the column's enum, pattern and exclusive minimum, if declared."""
    for spec in column_specs(schema):
        name = spec["name"]
        if name not in table.schema.names:
            continue
        values: list[Any] = table.column(name).to_pylist()
        if "enum" in spec:
            allowed = set(spec["enum"])
            bad = sorted({str(v) for v in values if v not in allowed})
            if bad:
                report.error(
                    f"parquet: {name} has {len(bad)} value(s) outside the contract enum, "
                    f"first: {bad[:3]}"
                )
        if "pattern" in spec:
            pattern = str(spec["pattern"])
            regex = re.compile(pattern)
            bad = sorted({str(v) for v in values if v is not None and not regex.fullmatch(str(v))})
            if bad:
                report.error(
                    f"parquet: {name} has {len(bad)} value(s) not matching {pattern!r}, "
                    f"first: {bad[:3]}"
                )
        if "exclusiveMinimum" in spec:
            bound = float(spec["exclusiveMinimum"])
            bad = sorted({v for v in values if v is None or not float(v) > bound})
            if bad:
                report.error(
                    f"parquet: {name} has {len(bad)} value(s) not strictly above {bound}, "
                    f"first: {bad[:3]}"
                )


def check_primary_key(table: pa.Table, keys: list[tuple[str, str | None]], report: Report) -> None:
    """Zero duplicate natural keys, and rows in ascending key order."""
    table_keys = row_keys(table, keys)
    seen: set[tuple[Any, ...]] = set()
    duplicates: list[tuple[Any, ...]] = []
    for key in table_keys:
        if key in seen and len(duplicates) < 3:
            duplicates.append(key)
        seen.add(key)
    if duplicates:
        report.error(
            f"duplicate natural primary keys: {len(table_keys) - len(seen)} of "
            f"{len(table_keys)} rows; first: {duplicates}"
        )
    for index, (actual, expected) in enumerate(zip(table_keys, sorted(table_keys), strict=True)):
        if actual != expected:
            report.error(
                f"rows are not sorted by the natural primary key: row {index} is {actual}, "
                f"expected {expected}"
            )
            break


def check_ri_invariants(table: pa.Table, report: Report) -> None:
    """Every Reserved Instance row satisfies its payment-option and amortization rules."""
    columns = [
        "commitment_family",
        "service",
        "region",
        "offering_type",
        "lease_contract_length",
        "purchase_option",
        "instance_type",
        "engine",
        "deployment_option",
        "usage_component",
        "upfront_fee",
        "recurring_hourly_rate",
        "effective_rate",
    ]
    if any(name not in table.schema.names for name in columns):
        return
    violations: dict[str, list[str]] = {
        "null": [],
        "All Upfront": [],
        "Partial Upfront": [],
        "No Upfront": [],
        "Heavy Utilization": [],
        "term": [],
        "effective_rate": [],
    }
    for row in table.select(columns).to_pylist():
        if row["commitment_family"] != rate_files.RI_FAMILY:
            continue
        context = {
            key: row.get(key) for key in _ROW_CONTEXT if key in row and row.get(key) is not None
        }
        upfront = row["upfront_fee"]
        recurring = row["recurring_hourly_rate"]
        effective = row["effective_rate"]
        term_hours = rate_files.TERM_HOURS.get(row["lease_contract_length"])
        if upfront is None or recurring is None or effective is None:
            violations["null"].append(str(context))
            continue
        if term_hours is None:
            violations["term"].append(str(context))
            continue
        option = row["purchase_option"]
        if option == "All Upfront" and not (recurring == 0.0 and upfront > 0.0):
            violations["All Upfront"].append(str(context))
        elif option == "Partial Upfront" and not (recurring > 0.0 and upfront > 0.0):
            violations["Partial Upfront"].append(str(context))
        elif option == "Heavy Utilization" and not (
            row["service"] == "dynamodb" and recurring > 0.0 and upfront > 0.0
        ):
            violations["Heavy Utilization"].append(str(context))
        elif option == "No Upfront" and not (recurring > 0.0 and upfront == 0.0):
            violations["No Upfront"].append(str(context))
        expected_rate = recurring + upfront / term_hours
        if abs(effective - expected_rate) >= RATE_TOLERANCE:
            violations["effective_rate"].append(
                f"{context}: effective_rate {effective} != {expected_rate}"
            )

    messages = {
        "null": "reserved_instance rows must not have NULL upfront_fee, recurring_hourly_rate or "
        "effective_rate",
        "All Upfront": "reserved_instance 'All Upfront' rows must have upfront_fee > 0.0 and "
        "recurring_hourly_rate == 0.0",
        "Partial Upfront": "reserved_instance 'Partial Upfront' rows must have upfront_fee > 0.0 "
        "and recurring_hourly_rate > 0.0",
        "No Upfront": "reserved_instance 'No Upfront' rows must have upfront_fee == 0.0 and "
        "recurring_hourly_rate > 0.0",
        "Heavy Utilization": "reserved_instance 'Heavy Utilization' rows must be dynamodb and have "
        "upfront_fee > 0.0 and recurring_hourly_rate > 0.0",
        "term": "reserved_instance rows must use a 1yr or 3yr lease_contract_length",
        "effective_rate": "reserved_instance effective_rate must equal recurring_hourly_rate + "
        "upfront_fee / term_hours",
    }
    for key, offenders in violations.items():
        if offenders:
            report.error(f"{messages[key]}: {len(offenders)} row(s), first: {offenders[:2]}")


def check_sp_invariants(table: pa.Table, report: Report) -> None:
    """Every Savings Plan row has NULL fees and a positive effective rate."""
    columns = [
        "commitment_family",
        "region",
        "service",
        "offering_type",
        "usage_component",
        "upfront_fee",
        "recurring_hourly_rate",
        "effective_rate",
    ]
    if any(name not in table.schema.names for name in columns):
        return
    non_null_fees: list[str] = []
    bad_rates: list[str] = []
    for row in table.select(columns).to_pylist():
        if row["commitment_family"] != SP_FAMILY:
            continue
        context = {
            key: row.get(key) for key in ("region", "service", "offering_type", "usage_component")
        }
        if row["upfront_fee"] is not None or row["recurring_hourly_rate"] is not None:
            non_null_fees.append(str(context))
        if row["effective_rate"] is None or not row["effective_rate"] > 0.0:
            bad_rates.append(str(context))
    if non_null_fees:
        report.error(
            "savings_plan rows must have NULL upfront_fee and recurring_hourly_rate: "
            f"{len(non_null_fees)} row(s), first: {non_null_fees[:2]}"
        )
    if bad_rates:
        report.error(
            "savings_plan rows must have an effective_rate > 0.0: "
            f"{len(bad_rates)} row(s), first: {bad_rates[:2]}"
        )


def check_manifest(
    parquet_path: Path,
    provenance: dict[str, Any],
    row_count: int | None,
    report: Report,
) -> None:
    """Verify the Parquet file and provenance against ``manifest.json``, when present."""
    manifest_path = parquet_path.with_name(MANIFEST_NAME)
    if not manifest_path.is_file():
        return  # reported by pricing_audit.origin_errors
    try:
        manifest: Any = json.loads(manifest_path.read_text())
    except json.JSONDecodeError as exc:
        report.error(f"manifest.json is not valid JSON: {exc}")
        return
    if not isinstance(manifest, dict):
        report.error("manifest.json must be a JSON object")
        return
    if manifest.get("schema_version") != provenance.get("version"):
        report.error(
            f"manifest.json: schema_version {manifest.get('schema_version')!r} != "
            f"provenance version {provenance.get('version')!r}"
        )
    files = manifest.get("files")
    if not isinstance(files, dict):
        report.error("manifest.json: files must map each artifact to its digest")
        return
    digest = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    size = parquet_path.stat().st_size
    entry = files.get(PARQUET_NAME)
    if not isinstance(entry, dict):
        report.error(f"manifest.json: no files.{PARQUET_NAME} entry")
    else:
        if entry.get("sha256") != digest:
            report.error(
                f"manifest.json: {PARQUET_NAME} sha256 mismatch: manifest "
                f"{entry.get('sha256')!r}, file {digest!r}"
            )
        if entry.get("bytes") != size:
            report.error(
                f"manifest.json: {PARQUET_NAME} bytes mismatch: manifest "
                f"{entry.get('bytes')!r}, file {size}"
            )
        if row_count is not None and entry.get("row_count") != row_count:
            report.error(
                f"manifest.json: {PARQUET_NAME} row_count mismatch: manifest "
                f"{entry.get('row_count')!r}, file {row_count}"
            )
    provenance_entry = files.get(PROVENANCE_NAME)
    if isinstance(provenance_entry, dict):
        provenance_path = parquet_path.with_name(PROVENANCE_NAME)
        provenance_digest = hashlib.sha256(provenance_path.read_bytes()).hexdigest()
        provenance_size = provenance_path.stat().st_size
        if provenance_entry.get("sha256") != provenance_digest:
            report.error(
                f"manifest.json: {PROVENANCE_NAME} sha256 mismatch: manifest "
                f"{provenance_entry.get('sha256')!r}, file {provenance_digest!r}"
            )
        if provenance_entry.get("bytes") != provenance_size:
            report.error(
                f"manifest.json: {PROVENANCE_NAME} bytes mismatch: manifest "
                f"{provenance_entry.get('bytes')!r}, file {provenance_size}"
            )


def check_parquet_matches_provenance(
    parquet_path: Path,
    provenance: dict[str, Any],
    row_count: int | None,
    report: Report,
) -> None:
    """The provenance's digest and row count must describe the Parquet file itself."""
    digest = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    declared = provenance.get("parquet_sha256")
    if declared != digest:
        report.error(
            f"{PROVENANCE_NAME}: parquet_sha256 {declared!r} != sha256 of {PARQUET_NAME} {digest!r}"
        )
    if row_count is not None and provenance.get("row_count") != row_count:
        report.error(
            f"{PROVENANCE_NAME}: row_count {provenance.get('row_count')!r} != "
            f"{row_count} row(s) in {PARQUET_NAME}"
        )


def forbidden_patterns(denylist: Path | None, report: Report) -> list[str]:
    """The built-in forbidden patterns plus every regex in ``denylist``."""
    patterns = list(BUILTIN_FORBIDDEN)
    if denylist is not None and denylist.is_file():
        patterns += [line.strip() for line in denylist.read_text().splitlines() if line.strip()]
    else:
        report.note("no denylist file; only the built-in forbidden-content patterns were checked")
    return patterns


def check_forbidden_text(raw: str, patterns: list[str], where: str, report: Report) -> None:
    """No local path, internal file name or denylisted name in the provenance text."""
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, raw, flags=re.IGNORECASE)
        if match:
            start = max(0, match.start() - 40)
            report.error(
                f"forbidden content in {where} (pattern #{index + 1}) near: "
                f"{raw[start : match.end() + 40]!r}"
            )


def check_forbidden_parquet(table: pa.Table, patterns: list[str], report: Report) -> None:
    """No local path, internal file name or denylisted name in any string column."""
    for name in table.schema.names:
        if not pa.types.is_string(table.schema.field(name).type):
            continue
        for value in sorted({str(v) for v in table.column(name).to_pylist() if v is not None}):
            check_forbidden_text(value, patterns, f"{PARQUET_NAME} column {name}", report)


def check_no_shrink(
    provenance: dict[str, Any],
    table: pa.Table | None,
    current_table: pa.Table | None,
    current_provenance: Path | None,
    report: Report,
) -> None:
    """The candidate keeps every exported slice and every region inside each slice."""
    if current_provenance is None or not current_provenance.is_file():
        return
    try:
        current: Any = json.loads(current_provenance.read_text())
    except json.JSONDecodeError:
        report.note(f"could not read {current_provenance.name}; no-shrink check skipped")
        return
    if not isinstance(current, dict):
        return
    current_slices = set(current.get("provenance", {}).get("exported_slices", []))
    new_slices = set(provenance.get("provenance", {}).get("exported_slices", []))
    dropped = sorted(current_slices - new_slices)
    if dropped:
        report.error(f"exported_slices dropped: {dropped}")
    if table is None or current_table is None:
        return
    for slice_name in sorted(current_slices & new_slices):
        service, _, family = str(slice_name).partition(".")
        missing = sorted(
            _slice_regions(current_table, service, family) - _slice_regions(table, service, family)
        )
        if missing:
            report.error(f"{slice_name}: regions dropped: {missing}")


def compare_rates(
    current: pa.Table, candidate: pa.Table, keys: list[tuple[str, str | None]]
) -> pricing_audit.Changes:
    """Compare ``effective_rate`` row by row on the natural primary key."""
    names = [name for name, _fill in keys]

    def keyed(table: pa.Table, rate: str) -> pa.Table:
        # A join never matches NULL keys, so show them as "-" (as the printed paths do).
        columns: list[Any] = [pc.fill_null(table.column(name), pa.scalar("-")) for name in names]
        return pa.table([*columns, table.column("effective_rate")], names=[*names, rate])

    old, new = keyed(current, "old"), keyed(candidate, "new")

    def paths(table: pa.Table) -> list[pricing_audit.PricePath]:
        return list(zip(*(table.column(name).to_pylist() for name in names), strict=True))

    joined = old.join(new, keys=names, join_type="inner")
    moved: Any = joined.filter(pc.not_equal(joined.column("old"), joined.column("new")))
    return pricing_audit.Changes(
        added=new.num_rows - joined.num_rows,
        removed=sorted(paths(old.join(new, keys=names, join_type="left anti"))),
        moved=sorted(
            zip(
                paths(moved),
                moved.column("old").to_pylist(),
                moved.column("new").to_pylist(),
                strict=True,
            )
        ),
    )


def group_offering(path: pricing_audit.PricePath) -> pricing_audit.PricePath:
    """Collapse region, term and payment option: they usually come and go together."""
    family, service, _region, offering, _term, _option, *rest = path
    return (family, service, "*", offering, "*", "*", *rest)


def _slice_regions(table: pa.Table, service: str, family: str) -> set[str]:
    """The regions a ``<service>.<commitment_family>`` slice covers in ``table``."""
    needed = ("service", "commitment_family", "region")
    if any(name not in table.schema.names for name in needed):
        return set()
    services = table.column("service").to_pylist()
    families = table.column("commitment_family").to_pylist()
    regions = table.column("region").to_pylist()
    return {
        str(region)
        for svc, fam, region in zip(services, families, regions, strict=True)
        if svc == service and fam == family
    }


# --------------------------------------------------------------------------- entry point


def locate_artifact(src: Path) -> Path:
    """Accept either the handoff directory or the Parquet file itself."""
    return src / PARQUET_NAME if src.is_dir() else src


def validate(
    parquet_path: Path,
    *,
    denylist: Path | None = DEFAULT_DENYLIST,
    current_rates: Path | None = None,
    current_provenance: Path | None = None,
    allow_removed: Sequence[str] = (),
    allow_price_change: Sequence[str] = (),
) -> Report:
    """Run every check on the handoff next to ``parquet_path`` and return the report."""
    report = Report()
    if current_rates is None:
        current_rates = RATES_DIR
    if current_provenance is None:
        current_provenance = PROVENANCE_PATH
    provenance_path = parquet_path.with_name(PROVENANCE_NAME)
    if not provenance_path.is_file():
        report.error(f"no {PROVENANCE_NAME} next to {parquet_path}")
        return report
    raw = provenance_path.read_text(encoding="utf-8")
    try:
        document: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        report.error(f"{PROVENANCE_NAME} is not valid JSON: {exc}")
        return report
    if not isinstance(document, dict):
        report.error(f"{PROVENANCE_NAME} must be a JSON object")
        return report
    provenance: dict[str, Any] = document

    schema = load_schema()
    check_provenance_schema(provenance, schema, report)

    table: pa.Table | None = None
    try:
        table = pq.read_table(parquet_path)
    except (OSError, pa.ArrowException) as exc:
        report.error(f"cannot read {parquet_path.name}: {exc}")

    row_count = table.num_rows if table is not None else None
    if table is not None:
        check_parquet_schema(table, schema, report)
        if schema_conforms(table, schema):
            check_column_values(table, schema, report)
            check_primary_key(table, key_columns(schema), report)
            check_ri_invariants(table, report)
            check_sp_invariants(table, report)

    check_parquet_matches_provenance(parquet_path, provenance, row_count, report)
    check_manifest(parquet_path, provenance, row_count, report)

    patterns = forbidden_patterns(denylist, report)
    check_forbidden_text(raw, patterns, PROVENANCE_NAME, report)
    if table is not None:
        check_forbidden_parquet(table, patterns, report)

    current_table = read_current(current_rates, schema) if current_rates.is_dir() else None
    check_no_shrink(provenance, table, current_table, current_provenance, report)
    if table is not None and current_table is not None and schema_conforms(table, schema):
        verdict = pricing_audit.check_changes(
            compare_rates(current_table, table, key_columns(schema)),
            group=group_offering,
            allow_removed=allow_removed,
            allow_price_change=allow_price_change,
        )
        report.errors += verdict.errors
        report.notes += verdict.notes
        report.accepted = verdict.accepted
    return report


def import_rates(parquet_path: Path, target: Path) -> list[Path]:
    """Replace the rate files in ``target`` with the rates of a validated delivery.

    Raises:
        ValueError: The files would not read back as exactly the delivered table.
    """
    table = pq.read_table(parquet_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=f".{target.name}.") as temp:
        written = rate_files.write_rates(table.to_pylist(), Path(temp))
        if not read_current(Path(temp), load_schema()).equals(table):
            raise ValueError(f"the rate files would not reproduce {parquet_path.name} exactly")
        target.mkdir(exist_ok=True)
        names = {path.name for path in written}
        for path in written:
            os.replace(path, target / path.name)
    for stale in target.glob("*.csv"):
        if stale.name not in names:
            stale.unlink()
    return [target / name for name in sorted(names)]


def copy_atomically(source: Path, target: Path) -> None:
    """Replace ``target`` with ``source`` without ever leaving a partial file behind."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    os.close(handle)
    try:
        shutil.copyfile(source, temp_name)
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("src", type=Path, help="handoff directory, or the Parquet file itself")
    parser.add_argument(
        "--check-only", action="store_true", help="validate, do not copy into pricing/"
    )
    parser.add_argument(
        "--denylist",
        type=Path,
        default=DEFAULT_DENYLIST,
        help="file of regexes (one per line) that must not appear in the artifact",
    )
    parser.add_argument(
        "--allow-removed",
        action="append",
        default=[],
        metavar="GLOB",
        help="accept the removal of matching prices (repeatable; recorded in the lock file)",
    )
    parser.add_argument(
        "--allow-price-change",
        action="append",
        default=[],
        metavar="GLOB",
        help="accept large moves of matching prices (repeatable; recorded in the lock file)",
    )
    args = parser.parse_args(argv)

    parquet_path = locate_artifact(args.src)
    if not parquet_path.is_file():
        print(f"error: no {PARQUET_NAME} at {parquet_path}", file=sys.stderr)
        return 2
    if not parquet_path.with_name(PROVENANCE_NAME).is_file():
        print(
            f"error: no {PROVENANCE_NAME} next to {parquet_path}",
            file=sys.stderr,
        )
        return 2

    report = validate(
        parquet_path,
        denylist=args.denylist,
        allow_removed=args.allow_removed,
        allow_price_change=args.allow_price_change,
    )
    manifest_path = parquet_path.with_name(MANIFEST_NAME)
    for problem in pricing_audit.origin_errors(manifest_path):
        (report.note if args.check_only else report.error)(problem)
    for note in report.notes:
        print(f"note: {note}")
    for err in report.errors:
        print(f"error: {err}", file=sys.stderr)
    if report.errors:
        print(
            f"\nREJECTED: {len(report.errors)} error(s); pricing/ left unchanged.", file=sys.stderr
        )
        return 1
    if args.check_only:
        print("\nOK: handoff passes every check (--check-only, nothing copied).")
        return 0

    try:
        rate_paths = import_rates(parquet_path, RATES_DIR)
    except ValueError as exc:
        print(f"error: {exc}\n\nREJECTED: pricing/ left unchanged.", file=sys.stderr)
        return 1
    copy_atomically(parquet_path.with_name(PROVENANCE_NAME), PROVENANCE_PATH)
    pricing_audit.write_lock(
        "aws_commitments",
        [PROVENANCE_PATH, *rate_paths],
        json.loads(PROVENANCE_PATH.read_text()),
        manifest_path,
        report.accepted,
    )
    print(
        f"\nIMPORTED {PARQUET_NAME} into {RATES_DIR} ({len(rate_paths)} files), with "
        f"{PROVENANCE_NAME} beside it. Next: make all."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
