"""Scenario templates (``curgen new`` / ``curgen new TEMPLATE [PATH]``).

Templates are commented scenario YAML files shipped under ``scenarios/templates/``, meant to be
copied and edited rather than run as they are. A ``catalog.yaml`` beside them lists each one::

    templates:
      - name: rightsizing        # CLI name
        file: rightsizing.yaml   # relative to scenarios/templates/
        summary: "One-line, plain-English description"

The catalog is located through :func:`curgen.data.data_root`, so ``curgen new`` works from an
installed wheel, where there is no ``scenarios/`` directory to copy from by hand.
"""

from __future__ import annotations

import difflib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from curgen.data import data_root

TEMPLATES_SUBDIR = ("scenarios", "templates")
CATALOG_FILENAME = "catalog.yaml"


class TemplateError(Exception):
    """The template catalog is malformed, or the copy cannot be written."""


class UnknownTemplateError(TemplateError):
    """No template has the requested name."""


@dataclass(frozen=True)
class Template:
    """One catalog entry."""

    name: str
    file: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        """Plain-dict form for ``--json``."""
        return asdict(self)


def templates_dir() -> Path:
    """The directory holding the template files and the catalog."""
    return data_root().joinpath(*TEMPLATES_SUBDIR)


def list_templates() -> list[Template]:
    """Every template, in catalog order.

    Raises:
        TemplateError: If the catalog is missing or malformed.
    """
    catalog = templates_dir() / CATALOG_FILENAME
    if not catalog.is_file():
        raise TemplateError(f"Template catalog not found: {catalog}")
    try:
        raw = yaml.safe_load(catalog.read_text(encoding="utf-8"))
        return [
            Template(name=str(e["name"]), file=str(e["file"]), summary=str(e.get("summary", "")))
            for e in raw["templates"]
        ]
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        raise TemplateError(f"Template catalog {catalog} is malformed: {exc!r}") from exc


def resolve_template(name: str) -> Path:
    """Path to the file of the template called ``name``.

    Raises:
        UnknownTemplateError: If no such template exists (the message lists valid names and, when
            one is close, a "did you mean" suggestion).
        TemplateError: If the template's file is missing.
    """
    templates = list_templates()
    for template in templates:
        if template.name == name:
            path = templates_dir() / template.file
            if not path.is_file():
                raise TemplateError(f"Template '{name}' points at a missing file: {path}")
            return path
    names = [t.name for t in templates]
    message = f"Unknown template '{name}'."
    close = difflib.get_close_matches(name, names, n=1)
    if close:
        message += f" Did you mean '{close[0]}'?"
    message += f" Available templates: {', '.join(names)}. Run 'curgen new' to list them."
    raise UnknownTemplateError(message)


def copy_template(name: str, dest: Path, *, force: bool = False) -> Path:
    """Copy the template called ``name`` to ``dest`` and return the path written.

    The template's header names its own repository path in the run command it shows; that
    path is rewritten to ``dest`` so the copy's comments describe the copy.

    Args:
        name: Template name from the catalog.
        dest: File to write. Its parent directory must exist.
        force: Overwrite ``dest`` if it already exists.

    Raises:
        TemplateError: If the template is unknown, ``dest`` exists and ``force`` is false,
            or ``dest``'s directory does not exist.
    """
    source = resolve_template(name)
    if dest.is_dir():
        raise TemplateError(f"{dest} is a directory; give a file path such as {dest / source.name}")
    if dest.exists() and not force:
        raise TemplateError(f"{dest} already exists; choose another path or pass --force")
    if not dest.parent.is_dir():
        raise TemplateError(f"Directory {dest.parent} does not exist")
    text = source.read_text(encoding="utf-8")
    text = text.replace(f"scenarios/templates/{source.name}", dest.as_posix())
    dest.write_text(text, encoding="utf-8")
    return dest
