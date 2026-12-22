#!/usr/bin/env python3
"""Validate an externally produced pricing artifact and import it as ``pricing/aws_pricing.json``.

CURGen does not fetch prices itself. A separate exporter builds the artifact from the
public AWS Price List offer files, in the layout ``pricing/aws_pricing.schema.json``
defines, and drops it in a handoff directory together with a ``manifest.json``. This
script is the gate between that directory and the repository. It:

1. checks the artifact's sha256 against the manifest (when one is present);
2. validates the artifact against ``pricing/aws_pricing.schema.json`` (JSON Schema);
3. checks completeness: every fixed key the schema marks ``x-required`` is present in
   every region block, or is listed in ``provenance.omitted`` (schema 2.1.0 and later),
   and the optional top-level ``platform_premiums`` only names instance types that have a
   Linux/Shared rate (schema 2.4.0 and later);
4. checks provenance: every service is accounted for as exported or preserved;
5. scans the raw file for content that must not be published (local paths, internal
   file names, and every pattern in ``--denylist``);
6. refuses an artifact that drops a service, region or single price the current one has, or
   moves a price by more than 10%, unless the change is listed in ``provenance.omitted`` or
   accepted with ``--allow-removed`` / ``--allow-price-change``;
7. runs the bundled scenarios against the current and the candidate artifact and
   prints pricing fallbacks per service, failing if an exported service still falls
   back on a key it does not list as omitted;
8. only then copies the artifact into ``pricing/`` (unless ``--check-only``) and records it in
   ``pricing/pricing.lock.json``.

The manifest is never copied, but an import needs one: its exporter commit and data snapshot go
into the lock file.

Usage:
    uv run python scripts/import_pricing.py HANDOFF_DIR_OR_FILE
    uv run python scripts/import_pricing.py HANDOFF_DIR --check-only   # exporter self-check
    make import-pricing SRC=HANDOFF_DIR

After a successful import, run ``uv run python scripts/gen_docs.py``, regenerate any
golden fixtures the new prices move, and run ``make all``.

Requires network access: no. Requires AWS credentials: no.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

import pricing_audit

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "pricing" / "aws_pricing.schema.json"
TARGET_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"
DEFAULT_DENYLIST = REPO_ROOT / ".private-denylist"
ARTIFACT_NAME = "aws_pricing.json"
MANIFEST_NAME = "manifest.json"

#: Scenarios run for the fallback comparison: everything except the 10k+ scale runs,
#: which take minutes and exercise no service the smaller ones miss.
SCENARIO_GLOBS = (
    "teaching/*.yaml",
    "archetypes/*.yaml",
    "scale/1k_resources.yaml",
    "scale/large_multi_service.yaml",
)

#: Content that must never ship in a public artifact, whatever the denylist says.
BUILTIN_FORBIDDEN = (
    r"/(Users|home)/",  # macOS and Linux home directories
    r"[A-Za-z]:\\\\",
    r"\b[\w-]+\.csv\b",
)

#: Schema versions from which provenance and completeness are enforced.
STRICT_FROM_VERSION = (2, 1)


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


# --------------------------------------------------------------------------- schema walking


def load_schema(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    """Load the pricing schema."""
    schema: dict[str, Any] = json.loads(path.read_text())
    return schema


def resolve(node: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Follow local ``$ref``s, merging sibling keywords over the referenced definition."""
    while "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported $ref {ref!r}")
        target = schema["$defs"][ref.removeprefix("#/$defs/")]
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    return node


def region_block_schema(service: str, schema: dict[str, Any]) -> dict[str, Any]:
    """The schema of one ``services.<service>.<region>`` block."""
    service_node = schema["properties"]["services"]["properties"][service]
    return resolve(service_node["additionalProperties"], schema)


def global_block_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema of the top-level ``global`` block (region-independent values)."""
    return resolve(schema["properties"]["global"], schema)


def child_schema(node: dict[str, Any], key: str, schema: dict[str, Any]) -> dict[str, Any] | None:
    """Schema for ``key`` under ``node``: a declared property, else the map's entry schema."""
    properties = node.get("properties", {})
    if key in properties:
        return resolve(properties[key], schema)
    entry = node.get("additionalProperties")
    if isinstance(entry, dict):
        return resolve(entry, schema)
    return None


def required_leaves(node: dict[str, Any], path: str, schema: dict[str, Any]) -> Iterator[str]:
    """Every dotted path a complete instance of ``node`` must carry, rooted at ``path``."""
    required = node.get("x-required", [])
    if not required:
        yield path
        return
    for key in required:
        sub = child_schema(node, key, schema)
        yield from required_leaves(sub or {}, f"{path}.{key}", schema)


def parse_version(version: str) -> tuple[int, ...]:
    """``"2.1.0"`` -> ``(2, 1, 0)``; anything unparsable sorts first."""
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return (0,)


# --------------------------------------------------------------------------- checks


def check_manifest(artifact_path: Path, data: dict[str, Any], report: Report) -> None:
    """Verify the artifact against ``manifest.json`` next to it, if there is one."""
    manifest_path = artifact_path.with_name(MANIFEST_NAME)
    if not manifest_path.is_file():
        return  # reported by pricing_audit.origin_errors
    manifest = json.loads(manifest_path.read_text())
    digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    if manifest.get("sha256") != digest:
        report.error(f"sha256 mismatch: manifest {manifest.get('sha256')}, file {digest}")
    if manifest.get("schema_version") != data.get("version"):
        report.error(
            f"manifest schema_version {manifest.get('schema_version')!r} != "
            f"artifact version {data.get('version')!r}"
        )


def check_schema(data: dict[str, Any], schema: dict[str, Any], report: Report) -> None:
    """JSON Schema validation (types, bounds, key names, provenance shape)."""
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    for err in errors[:50]:
        where = ".".join(str(p) for p in err.absolute_path) or "<root>"
        report.error(f"schema: {where}: {err.message}")
    if len(errors) > 50:
        report.error(f"schema: ... and {len(errors) - 50} more")


def check_completeness(
    data: dict[str, Any], schema: dict[str, Any], report: Report, *, strict: bool
) -> None:
    """Every ``x-required`` key is present or covered by an ``omitted`` glob."""
    omitted = data.get("provenance", {}).get("omitted", [])

    def covered(path: str) -> bool:
        return any(fnmatch.fnmatchcase(path, pattern) for pattern in omitted)

    missing: list[str] = []

    def walk(node: dict[str, Any], value: Any, path: str) -> None:
        if not isinstance(value, dict):
            return
        for key in node.get("x-required", []):
            if key not in value:
                required = child_schema(node, key, schema) or {}
                missing.extend(
                    p for p in required_leaves(required, f"{path}.{key}", schema) if not covered(p)
                )
        for key, child in value.items():
            sub = child_schema(node, key, schema)
            if sub is not None:
                walk(sub, child, f"{path}.{key}")

    services = data.get("services", {})
    for service in sorted(services):
        if service not in schema["properties"]["services"]["properties"]:
            continue  # unknown services are a schema error, reported by check_schema
        block_schema = region_block_schema(service, schema)
        for region in sorted(services[service]):
            walk(block_schema, services[service][region], f"{service}.{region}")

    walk(global_block_schema(schema), data.get("global", {}), "global")

    if not missing:
        return
    by_service = Counter(path.split(".", 1)[0] for path in missing)
    summary = ", ".join(f"{svc} {n}" for svc, n in sorted(by_service.items()))
    message = f"incomplete region blocks ({len(missing)} required keys missing: {summary}); first: {missing[:5]}"
    if strict:
        report.error(message + ". List keys with no AWS source in provenance.omitted.")
    else:
        report.note(message)


def check_platform_premiums(data: dict[str, Any], report: Report, *, strict: bool) -> None:
    """``platform_premiums`` is a delta per instance type, so each named type must be sold.

    The key is optional (schema 2.4.0 introduced it), but when present it is not
    per region: a type's premium applies everywhere its Linux/Shared rate exists,
    so a type with no such rate anywhere is an export error rather than a gap.
    Strict artifacts also have to record the derivation in ``provenance.derived``.
    """
    premiums = data.get("platform_premiums")
    if not premiums:
        return
    if not isinstance(premiums, dict):
        return  # shape is a schema error, reported by check_schema
    sold = {
        instance_type
        for region in data.get("services", {}).get("ec2", {}).values()
        for instance_type in region
    }
    named = {
        instance_type
        for by_tenancy in premiums.get("ec2", {}).values()
        for types in by_tenancy.values()
        for instance_type in types
    }
    orphans = sorted(named - sold)
    if orphans:
        report.error(
            "platform_premiums names instance types with no Linux/Shared rate in "
            f"services.ec2: {orphans[:10]}"
        )
    if strict and "platform_premiums.ec2.*.*.*" not in data.get("provenance", {}).get(
        "derived", []
    ):
        report.error(
            "provenance.derived must list platform_premiums.ec2.*.*.* "
            "(each premium is derived from the regional rows)"
        )


def check_provenance(data: dict[str, Any], schema: dict[str, Any], report: Report) -> None:
    """Exported and preserved services partition the service set, and every exported
    service's AWS offers are dated."""
    provenance = data.get("provenance", {})
    services = set(data.get("services", {}))
    exported = set(provenance.get("exported_services", []))
    preserved = set(provenance.get("preserved_services", []))
    if exported & preserved:
        report.error(
            f"provenance: services both exported and preserved: {sorted(exported & preserved)}"
        )
    if exported | preserved != services:
        report.error(
            "provenance: exported_services + preserved_services must list exactly the services in "
            f"the artifact; unaccounted {sorted(services - exported - preserved)}, "
            f"unknown {sorted((exported | preserved) - services)}"
        )
    dated = set(provenance.get("offers", {}))
    service_schemas = schema["properties"]["services"]["properties"]
    for service in sorted(exported & set(service_schemas)):
        undated = [o for o in service_schemas[service].get("x-offers", []) if o not in dated]
        if undated:
            report.error(
                f"provenance.offers has no publication date for {service}'s offer(s) {undated}"
            )
    if preserved:
        report.note(
            f"{len(preserved)} service(s) carried over from the previous artifact, not exported: "
            f"{sorted(preserved)}. Launch requires none."
        )


def check_forbidden(raw: str, denylist: Path | None, report: Report) -> None:
    """No local paths, internal file names or denylisted names anywhere in the file."""
    patterns = list(BUILTIN_FORBIDDEN)
    if denylist is not None and denylist.is_file():
        patterns += [line.strip() for line in denylist.read_text().splitlines() if line.strip()]
    else:
        report.note("no denylist file; only the built-in forbidden-content patterns were checked")
    for pattern in patterns:
        match = re.search(pattern, raw, flags=re.IGNORECASE)
        if match:
            start = max(0, match.start() - 40)
            report.error(
                f"forbidden content (pattern #{patterns.index(pattern) + 1}) near: {raw[start : match.end() + 40]!r}"
            )


def check_no_shrink(data: dict[str, Any], current: dict[str, Any] | None, report: Report) -> None:
    """The candidate keeps every service, region and global key the current artifact has."""
    if current is None:
        return
    new_services = data.get("services", {})
    for service, regions in current.get("services", {}).items():
        if service not in new_services:
            report.error(f"service dropped: {service}")
            continue
        dropped = sorted(set(regions) - set(new_services[service]))
        if dropped:
            report.error(f"{service}: regions dropped: {dropped}")
    dropped_global = sorted(set(current.get("global", {})) - set(data.get("global", {})))
    if dropped_global:
        report.error(f"global: keys dropped: {dropped_global}")


# --------------------------------------------------------------------------- scenario fallbacks


def scenario_paths() -> list[Path]:
    """The scenarios used for the fallback comparison."""
    root = REPO_ROOT / "scenarios"
    return sorted({p for pattern in SCENARIO_GLOBS for p in root.glob(pattern)})


def run_fallbacks(artifact: Path) -> set[tuple[str, str, str]]:
    """Run every comparison scenario against ``artifact``; return distinct fallbacks."""
    fallbacks: set[tuple[str, str, str]] = set()
    with tempfile.TemporaryDirectory(prefix="curgen-import-") as tmp:
        data_dir = Path(tmp) / "data"
        (data_dir / "pricing").mkdir(parents=True)
        shutil.copyfile(artifact, data_dir / "pricing" / ARTIFACT_NAME)
        for name in ("schemas", "scenarios"):
            (data_dir / name).symlink_to(REPO_ROOT / name)
        env = {**os.environ, "CURGEN_DATA_DIR": str(data_dir)}
        for scenario in scenario_paths():
            out = Path(tmp) / "out" / scenario.stem
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "curgen.cli",
                    "run",
                    f"--scenario={scenario}",
                    f"--output={out}",
                ],
                env=env,
                check=True,
                capture_output=True,
                cwd=REPO_ROOT,
            )
            for manifest in out.glob("*/manifest.json"):
                diagnostics = json.loads(manifest.read_text()).get("diagnostics", {})
                fallbacks.update(tuple(entry) for entry in diagnostics.get("pricing_fallbacks", []))
    return fallbacks


def check_fallbacks(candidate: Path, data: dict[str, Any], report: Report) -> None:
    """Compare fallbacks before and after; exported services must not fall back."""
    before = run_fallbacks(TARGET_PATH) if TARGET_PATH.is_file() else set()
    after = run_fallbacks(candidate)
    services = sorted({f[0] for f in before | after})
    rows = [
        f"  {svc:<16} {sum(f[0] == svc for f in before):>6} -> {sum(f[0] == svc for f in after):>6}"
        for svc in services
    ]
    report.note(
        f"pricing fallbacks across {len(scenario_paths())} scenarios (current -> candidate):\n"
        + ("\n".join(rows) if rows else "  none")
    )
    provenance = data.get("provenance")
    if provenance is None:
        return
    exported = set(provenance.get("exported_services", []))
    omitted = provenance.get("omitted", [])
    unexplained = sorted(
        f
        for f in after
        if f[0] in exported
        and not any(fnmatch.fnmatchcase(f"{f[0]}.{f[1]}.{f[2]}", pattern) for pattern in omitted)
    )
    for service, region, key in unexplained[:20]:
        report.error(
            f"exported service falls back: {service} {region} {key} (not in provenance.omitted)"
        )


# --------------------------------------------------------------------------- entry point


def locate_artifact(src: Path) -> Path:
    """Accept either the handoff directory or the artifact file itself."""
    return src / ARTIFACT_NAME if src.is_dir() else src


def validate(
    artifact_path: Path,
    *,
    denylist: Path | None = DEFAULT_DENYLIST,
    run_scenarios: bool = True,
    current_path: Path | None = TARGET_PATH,
    allow_removed: Sequence[str] = (),
    allow_price_change: Sequence[str] = (),
) -> Report:
    """Run every check on ``artifact_path`` and return the report."""
    report = Report()
    raw = artifact_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        report.error(f"not valid JSON: {exc}")
        return report
    schema = load_schema()
    strict = parse_version(str(data.get("version", ""))) >= STRICT_FROM_VERSION
    if not strict:
        report.note(
            f"schema version {data.get('version')!r} predates "
            f"{'.'.join(map(str, STRICT_FROM_VERSION))}: provenance and completeness not enforced"
        )

    check_manifest(artifact_path, data, report)
    check_schema(data, schema, report)
    check_completeness(data, schema, report, strict=strict)
    check_platform_premiums(data, report, strict=strict)
    if strict:
        check_provenance(data, schema, report)
    check_forbidden(raw, denylist, report)
    current = (
        json.loads(current_path.read_text()) if current_path and current_path.is_file() else None
    )
    if current_path is not None and current_path.resolve() != artifact_path.resolve():
        check_no_shrink(data, current, report)
        if current is not None:
            verdict = pricing_audit.check_changes(
                pricing_audit.compare_pricing(current, data),
                omitted=data.get("provenance", {}).get("omitted", []),
                allow_removed=allow_removed,
                allow_price_change=allow_price_change,
            )
            report.errors += verdict.errors
            report.notes += verdict.notes
            report.accepted = verdict.accepted
    if run_scenarios and not report.errors:
        check_fallbacks(artifact_path, data, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("src", type=Path, help="handoff directory, or the artifact file itself")
    parser.add_argument(
        "--check-only", action="store_true", help="validate, do not copy into pricing/"
    )
    parser.add_argument(
        "--skip-scenarios", action="store_true", help="skip the scenario fallback comparison"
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

    artifact = locate_artifact(args.src)
    if not artifact.is_file():
        print(f"error: no artifact at {artifact}", file=sys.stderr)
        return 2

    report = validate(
        artifact,
        denylist=args.denylist,
        run_scenarios=not args.skip_scenarios,
        allow_removed=args.allow_removed,
        allow_price_change=args.allow_price_change,
    )
    manifest_path = artifact.with_name(MANIFEST_NAME)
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
        print("\nOK: artifact passes every check (--check-only, nothing copied).")
        return 0
    shutil.copyfile(artifact, TARGET_PATH)
    pricing_audit.write_lock(
        "aws_pricing",
        [TARGET_PATH],
        json.loads(TARGET_PATH.read_text()),
        manifest_path,
        report.accepted,
    )
    print(
        f"\nIMPORTED into {TARGET_PATH} and recorded in {pricing_audit.LOCK_NAME}. Next: uv run python scripts/gen_docs.py, "
        "regenerate golden fixtures the prices move, make all."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
