"""Named scenario presets (``curgen presets`` / ``curgen run --preset NAME``).

Presets are ordinary scenario YAML files shipped under ``scenarios/presets/`` plus a
``catalog.yaml`` that describes them for humans::

    presets:
      - name: startup            # CLI name
        file: startup.yaml       # relative to scenarios/presets/
        category: size           # "size" or "workload"
        team: "~10 people"
        summary: "One-line, plain-English description"
        duration_days: 30
        monthly_spend_usd: 18000
        resources: 300

The catalog is located through :func:`curgen.data.data_root`, so it works from a source
checkout and from an installed wheel alike.
"""

from __future__ import annotations

import difflib
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

import yaml

from curgen.data import data_root

if TYPE_CHECKING:
    from pathlib import Path

PRESETS_SUBDIR = ("scenarios", "presets")
CATALOG_FILENAME = "catalog.yaml"

#: Display order of categories; size presets come first.
CATEGORY_ORDER = ("size", "workload")


class PresetError(Exception):
    """A preset name is unknown, or the preset catalog is missing or malformed."""


@dataclass(frozen=True)
class Preset:
    """One catalog entry."""

    name: str
    file: str
    category: str
    team: str
    summary: str
    duration_days: int
    monthly_spend_usd: float
    resources: int

    def to_dict(self) -> dict[str, Any]:
        """Plain-dict form for ``--json``."""
        return asdict(self)


def presets_dir() -> Path:
    """The directory holding the preset scenario files and the catalog."""
    return data_root().joinpath(*PRESETS_SUBDIR)


def list_presets() -> list[Preset]:
    """Every preset in the catalog, size presets first, otherwise in catalog order.

    Raises:
        PresetError: If the catalog is missing or malformed.
    """
    catalog = presets_dir() / CATALOG_FILENAME
    if not catalog.is_file():
        raise PresetError(f"Preset catalog not found: {catalog}")
    try:
        raw = yaml.safe_load(catalog.read_text(encoding="utf-8"))
        entries = raw["presets"]
        presets = [
            Preset(
                name=str(e["name"]),
                file=str(e["file"]),
                category=str(e.get("category", "workload")),
                team=str(e.get("team", "")),
                summary=str(e.get("summary", "")),
                duration_days=int(e.get("duration_days", 0)),
                monthly_spend_usd=float(e.get("monthly_spend_usd", 0)),
                resources=int(e.get("resources", 0)),
            )
            for e in entries
        ]
    except (yaml.YAMLError, KeyError, TypeError, ValueError) as exc:
        raise PresetError(f"Preset catalog {catalog} is malformed: {exc!r}") from exc

    def rank(p: Preset) -> int:
        return (
            CATEGORY_ORDER.index(p.category)
            if p.category in CATEGORY_ORDER
            else len(CATEGORY_ORDER)
        )

    return sorted(presets, key=rank)  # sorted() is stable: catalog order within a category


def resolve_preset(name: str) -> Path:
    """Path to the scenario file of the preset called ``name``.

    Raises:
        PresetError: If no such preset exists (the message lists valid names and, when one
            is close, a "did you mean" suggestion) or the file is missing.
    """
    presets = list_presets()
    for preset in presets:
        if preset.name == name:
            path = presets_dir() / preset.file
            if not path.is_file():
                raise PresetError(f"Preset '{name}' points at a missing file: {path}")
            return path
    names = [p.name for p in presets]
    message = f"Unknown preset '{name}'."
    close = difflib.get_close_matches(name, names, n=1)
    if close:
        message += f" Did you mean '{close[0]}'?"
    message += f" Available presets: {', '.join(names)}. Run 'curgen presets' for details."
    raise PresetError(message)
