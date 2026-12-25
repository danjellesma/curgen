#!/usr/bin/env python3
"""What changed in a pricing delivery, and where the committed pricing files came from.

Shared by ``scripts/import_pricing.py`` and ``scripts/import_commitments_pricing.py``:

- :func:`check_changes` compares a candidate with the current file price by price. A price that
  disappears, or moves by more than :data:`PRICE_MOVE_LIMIT`, fails the import until the
  maintainer accepts it with ``--allow-removed`` or ``--allow-price-change``.
- ``pricing/pricing.lock.json`` records, for each imported artifact, the file hashes, the
  exporter commit, the data snapshot, the AWS offer dates and every accepted change. Only the
  import scripts write it, so a hand edit to a pricing file no longer matches its hash.

Usage:
    uv run python scripts/pricing_audit.py    # check pricing/ against the lock file
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRICING_DIR = Path(__file__).resolve().parents[1] / "pricing"
LOCK_NAME = "pricing.lock.json"

#: Largest relative price move that needs no sign-off.
PRICE_MOVE_LIMIT = 0.10

#: Groups printed per kind of change before the rest are only counted.
MAX_GROUPS = 20

PricePath = tuple[str, ...]


@dataclass
class Changes:
    """Differences between two artifacts, keyed by price path."""

    added: int = 0
    removed: list[PricePath] = field(default_factory=list)
    #: (path, current, candidate) for every number that differs.
    moved: list[tuple[PricePath, float, float]] = field(default_factory=list)


@dataclass
class Verdict:
    """The outcome of :func:`check_changes`."""

    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: The accepted patterns that matched something, for the lock file.
    accepted: dict[str, list[str]] = field(default_factory=dict)


# --------------------------------------------------------------------------- comparing


def leaves(node: Any, path: PricePath = ()) -> Iterator[tuple[PricePath, Any]]:
    """Every leaf of a nested dict, as ``(path, value)``."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from leaves(value, (*path, key))
    else:
        yield path, node


def price_leaves(data: dict[str, Any]) -> dict[PricePath, Any]:
    """Every priced leaf of ``aws_pricing.json``.

    Paths under ``services`` start at the service, as ``provenance.omitted`` spells them;
    the other blocks keep their own name first (``global.eks...``).
    """
    result = dict(leaves(data.get("services", {})))
    for block, value in data.items():
        if block != "services" and isinstance(value, dict) and block != "provenance":
            result.update(leaves(value, (block,)))
    return result


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def compare_pricing(current: dict[str, Any], candidate: dict[str, Any]) -> Changes:
    """Compare two ``aws_pricing.json`` documents."""
    old, new = price_leaves(current), price_leaves(candidate)
    return Changes(
        added=len(new.keys() - old.keys()),
        removed=sorted(old.keys() - new.keys()),
        moved=[
            (path, float(old[path]), float(new[path]))
            for path in sorted(old.keys() & new.keys())
            if _is_number(old[path]) and _is_number(new[path]) and old[path] != new[path]
        ],
    )


def group_by_region(path: PricePath) -> PricePath:
    """Collapse the region of a ``services`` path, so one group covers every region."""
    if path[0] in ("global", "data_transfer", "platform_premiums") or len(path) < 3:
        return path
    return (path[0], "*", *path[2:])


def check_changes(
    changes: Changes,
    *,
    group: Callable[[PricePath], PricePath] = group_by_region,
    omitted: Sequence[str] = (),
    allow_removed: Sequence[str] = (),
    allow_price_change: Sequence[str] = (),
) -> Verdict:
    """Fail on every removed price and large move that nobody has accounted for.

    A removal is accounted for by ``provenance.omitted`` or ``allow_removed``; a move by
    ``allow_price_change``. Each unexplained group is printed as a pattern the matching
    option accepts, so signing off is a deliberate copy and paste.
    """
    verdict = Verdict()
    large = [
        (path, old, new)
        for path, old, new in changes.moved
        if old == 0 or abs(new / old - 1) > PRICE_MOVE_LIMIT
    ]
    verdict.notes.append(
        f"prices: {changes.added} added, {len(changes.removed)} removed, {len(changes.moved)} "
        f"changed ({len(large)} by more than {PRICE_MOVE_LIMIT:.0%})"
    )

    def unexplained(paths: list[PricePath], allowed: Sequence[str], kind: str) -> list[PricePath]:
        used: set[str] = set()
        left = []
        for path in paths:
            dotted = ".".join(path)
            matching = {p for p in allowed if fnmatch.fnmatchcase(dotted, p)}
            used |= matching
            if not matching and not (
                kind == "removed" and any(fnmatch.fnmatchcase(dotted, p) for p in omitted)
            ):
                left.append(path)
        if used:
            verdict.accepted[kind] = sorted(used)
        return left

    removed = Counter(
        ".".join(group(p)) for p in unexplained(changes.removed, allow_removed, "removed")
    )
    if removed:
        verdict.errors.append(
            _summary(
                f"{sum(removed.values())} price(s) removed without an entry in "
                "provenance.omitted; accept each with --allow-removed",
                [f"'{name}' ({count})" for name, count in removed.most_common()],
            )
        )

    moves: dict[str, list[tuple[float, float]]] = {}
    left = set(unexplained([path for path, _, _ in large], allow_price_change, "price_change"))
    for path, old, new in large:
        if path in left:
            moves.setdefault(".".join(group(path)), []).append((old, new))
    if moves:
        ordered = sorted(moves.items(), key=lambda item: (-len(item[1]), item[0]))
        verdict.errors.append(
            _summary(
                f"{sum(map(len, moves.values()))} price(s) moved by more than "
                f"{PRICE_MOVE_LIMIT:.0%}; accept each with --allow-price-change",
                [
                    f"'{name}' ({len(pairs)}, for example {pairs[0][0]:g} -> {pairs[0][1]:g})"
                    for name, pairs in ordered
                ],
            )
        )
    return verdict


def _summary(title: str, groups: list[str]) -> str:
    lines = [f"{title}:", *(f"    {group}" for group in groups[:MAX_GROUPS])]
    if len(groups) > MAX_GROUPS:
        lines.append(f"    ... and {len(groups) - MAX_GROUPS} more group(s)")
    return "\n".join(lines)


# --------------------------------------------------------------------------- the lock file


def sha256(path: Path) -> str:
    """Hex digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def origin_errors(manifest_path: Path) -> list[str]:
    """Why a delivery cannot be traced to committed exporter code and a data snapshot."""
    if not manifest_path.is_file():
        return [f"no {manifest_path.name} beside the artifact, so its origin is unknown"]
    try:
        manifest = json.loads(manifest_path.read_text())
    except json.JSONDecodeError as exc:
        return [f"{manifest_path.name} is not valid JSON: {exc}"]
    errors = []
    for key in ("exporter_commit", "data_snapshot"):
        value = manifest.get(key)
        if not value or value == "unknown":
            errors.append(f"{manifest_path.name} has no {key}")
        elif str(value).endswith("-dirty"):
            errors.append(f"{manifest_path.name}: {key} {value} includes uncommitted changes")
    return errors


def describe(document: dict[str, Any]) -> dict[str, Any]:
    """The lock fields that repeat what an artifact says about itself."""
    provenance = document["provenance"]
    return {
        "schema_version": document["version"],
        "last_updated": document["last_updated"],
        "generator_version": provenance["generator_version"],
        "offers": provenance["offers"],
    }


def write_lock(
    name: str,
    files: Sequence[Path],
    document: dict[str, Any],
    manifest_path: Path,
    accepted: dict[str, list[str]],
) -> Path:
    """Record an imported artifact in the lock file, keeping other entries.

    The lock file sits beside ``files[0]``, and names every file relative to itself.
    """
    lock_path = files[0].with_name(LOCK_NAME)
    lock = json.loads(lock_path.read_text()) if lock_path.is_file() else {}
    manifest = json.loads(manifest_path.read_text())
    lock[name] = {
        "files": {path.relative_to(lock_path.parent).as_posix(): sha256(path) for path in files},
        "exporter_commit": manifest["exporter_commit"],
        "data_snapshot": manifest["data_snapshot"],
        **describe(document),
        "accepted_changes": accepted,
        # A delivery that changes only part of the file says so here.
        **({"note": manifest["note"]} if manifest.get("note") else {}),
    }
    lock_path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n")
    return lock_path


#: Artifact name -> (globs of the files the lock must cover, the one with the provenance).
ARTIFACTS = {
    "aws_pricing": (("aws_pricing.json",), "aws_pricing.json"),
    "aws_commitments": (
        ("commitments/*", "aws_commitments_provenance.json"),
        "aws_commitments_provenance.json",
    ),
}


def verify_lock(pricing_dir: Path = PRICING_DIR) -> list[str]:
    """Every way the committed pricing files disagree with the lock file."""
    lock = json.loads((pricing_dir / LOCK_NAME).read_text())
    errors = []
    if set(lock) != set(ARTIFACTS):
        errors.append(f"{LOCK_NAME} covers {sorted(lock)}, expected {sorted(ARTIFACTS)}")
    for name in sorted(set(lock) & set(ARTIFACTS)):
        patterns, described_by = ARTIFACTS[name]
        files = sorted(
            path.relative_to(pricing_dir).as_posix()
            for pattern in patterns
            for path in pricing_dir.glob(pattern)
        )
        entry = lock[name]
        if set(entry["files"]) != set(files):
            errors.append(f"{name}: files are {sorted(entry['files'])}, expected {files}")
        for filename in files:
            if entry["files"].get(filename) != sha256(pricing_dir / filename):
                errors.append(
                    f"{filename} is not the file that was imported. Pricing files are never "
                    "edited by hand: import a new delivery (see pricing/README.md)"
                )
        for key, value in describe(json.loads((pricing_dir / described_by).read_text())).items():
            if entry.get(key) != value:
                errors.append(f"{name}: {key} differs from {described_by}")
    return errors


def main() -> int:
    errors = verify_lock()
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if not errors:
        print(f"OK: pricing/ matches {LOCK_NAME}.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
