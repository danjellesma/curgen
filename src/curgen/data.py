"""Locate CURGen's bundled data files.

CURGen ships the following kinds of non-Python data:

- ``pricing/aws_pricing.json`` — the price snapshot the billing engine reads
- ``pricing/commitments/*.csv`` + ``pricing/aws_commitments_provenance.json`` — the
  Reserved Instance and Savings Plan rates, loaded only when a scenario declares commitments
- ``pricing/aws_commitments.schema.json`` — the contract a commitment pricing delivery is
  validated against, and the declaration of its rate columns
- ``schemas/*.json`` — the pinned CUR 2.0 and FOCUS column definitions
- ``scenarios/`` — the example scenarios the README and the tests use

In a **git checkout** these live at the repository root, which is the layout
contributors, ``scripts/update_pricing.py`` and the test-suite all expect. In an
**installed wheel** the repository root does not exist, so ``[tool.hatch.build.targets.wheel]``
force-includes them a second time under ``curgen/_data/``. :func:`data_root` resolves which
layout is in play.

Resolution order:

1. ``CURGEN_DATA_DIR`` — explicit override, for tests and unusual installs.
2. ``curgen/_data/`` next to this module — an installed wheel.
3. The repository root, two levels up — a source checkout.

Every loader in the codebase goes through here rather than walking up from ``__file__``,
because that walk assumed a checkout and made ``pip install curgen`` fail at runtime with
``FileNotFoundError`` rather than degrade.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Environment variable that overrides data resolution entirely.
DATA_DIR_ENV_VAR = "CURGEN_DATA_DIR"

_PACKAGE_DIR: Path = Path(__file__).resolve().parent
_PACKAGED_DATA_DIR: Path = _PACKAGE_DIR / "_data"
_REPO_ROOT: Path = _PACKAGE_DIR.parents[1]


def data_root() -> Path:
    """Return the directory holding ``pricing/``, ``schemas/`` and ``scenarios/``.

    Returns:
        The override directory if ``CURGEN_DATA_DIR`` is set, else the packaged
        ``curgen/_data/`` directory when it exists, else the repository root.
    """
    override = os.environ.get(DATA_DIR_ENV_VAR)
    if override:
        return Path(override)
    if _PACKAGED_DATA_DIR.is_dir():
        return _PACKAGED_DATA_DIR
    return _REPO_ROOT


#: The price snapshot. Overridable per-instance via ``PricingLoader(pricing_file=...)``.
PRICING_JSON: Path = data_root() / "pricing" / "aws_pricing.json"

#: Directory of Reserved Instance and Savings Plan list rates. Loaded lazily, only by commitment scenarios.
COMMITMENTS_RATES_DIR: Path = data_root() / "pricing" / "commitments"

#: Human-readable provenance for the commitment rates.
COMMITMENTS_PROVENANCE_JSON: Path = data_root() / "pricing" / "aws_commitments_provenance.json"

#: Contract for the commitment rates and their provenance; the import gate validates against it.
COMMITMENTS_SCHEMA_JSON: Path = data_root() / "pricing" / "aws_commitments.schema.json"

#: Pinned column definitions for the CUR 2.0 and FOCUS renderers.
SCHEMAS_DIR: Path = data_root() / "schemas"
CUR2_COLUMNS_JSON: Path = SCHEMAS_DIR / "cur2_columns.json"
FOCUS_V1_2_COLUMNS_JSON: Path = SCHEMAS_DIR / "focus_v1_2_columns.json"
FOCUS_V1_4_COLUMNS_JSON: Path = SCHEMAS_DIR / "focus_v1_4_columns.json"
FOCUS_V1_5_COLUMNS_JSON: Path = SCHEMAS_DIR / "focus_v1_5_columns.json"

#: Example scenarios, shipped so an installed CLI has something to run.
SCENARIOS_DIR: Path = data_root() / "scenarios"


def example_scenario(*parts: str) -> Path:
    """Build a path to a shipped example scenario.

    Args:
        *parts: Path components under ``scenarios/``, e.g.
            ``example_scenario("teaching", "cost_change_detection.yaml")``.

    Returns:
        An absolute path. The file may not exist if it was not shipped in this
        install; callers should check ``.exists()`` before using it.
    """
    return SCENARIOS_DIR.joinpath(*parts)


def missing_data() -> list[Path]:
    """Return which required data files are absent, for a clear error message.

    A single missing file used to surface as ``FileNotFoundError`` from deep inside
    the loader with no hint about packaging. Callers can use this to say something
    actionable instead.

    Returns:
        Paths that were expected but are not present.
    """
    expected = (
        PRICING_JSON,
        COMMITMENTS_RATES_DIR,
        COMMITMENTS_PROVENANCE_JSON,
        COMMITMENTS_SCHEMA_JSON,
        CUR2_COLUMNS_JSON,
        FOCUS_V1_2_COLUMNS_JSON,
        FOCUS_V1_4_COLUMNS_JSON,
        FOCUS_V1_5_COLUMNS_JSON,
    )
    return [path for path in expected if not path.exists()]
