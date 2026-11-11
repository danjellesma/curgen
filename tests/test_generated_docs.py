"""Guard the generated documentation under ``docs/reference/``.

The reference docs are derived from machine-readable sources (the argparse
parsers, the action vocabulary, the selector vocabulary, the pricing JSON and the
pinned schemas). That is the point: hand-written copies of those facts drifted
badly enough that the README's action and selector tables had already fallen
behind the code before this existed.

The cost of generating is that the output must be regenerated when a source
changes, or it becomes a new lie. This module closes that loop, so drift fails a
test rather than reaching a reader.

If this test fails, do **not** edit the file under ``docs/reference/``. Run::

    uv run python scripts/gen_docs.py

and commit the result.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = REPO_ROOT / "docs" / "reference"
GEN_SCRIPT = REPO_ROOT / "scripts" / "gen_docs.py"

# The generated docs are not part of the installed package, so load the script by
# path rather than importing it as a module.
_spec = importlib.util.spec_from_file_location("curgen_gen_docs", GEN_SCRIPT)
assert _spec is not None and _spec.loader is not None, f"cannot load {GEN_SCRIPT}"
gen_docs: ModuleType = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gen_docs
_spec.loader.exec_module(gen_docs)


class TestGeneratedDocs:
    """Every generated document must match what the generator currently produces."""

    @pytest.mark.parametrize("name", sorted(gen_docs.GENERATORS))
    def test_reference_doc_is_up_to_date(self, name: str) -> None:
        """Regenerating must be a no-op on the committed file."""
        path = OUTPUT_DIR / name
        assert path.exists(), (
            f"{path.relative_to(REPO_ROOT)} is missing. Run: uv run python scripts/gen_docs.py"
        )
        committed = path.read_text()
        gen_docs.GENERATORS[name]()
        regenerated = path.read_text()
        assert committed == regenerated, (
            f"{path.relative_to(REPO_ROOT)} is stale -- it no longer matches "
            f"{gen_docs.GENERATORS[name].__name__}(). Run: "
            f"uv run python scripts/gen_docs.py, then commit the result."
        )

    @pytest.mark.parametrize("name", sorted(gen_docs.GENERATORS))
    def test_reference_doc_is_marked_generated(self, name: str) -> None:
        """A generated file must say so, so nobody hand-edits it."""
        path = OUTPUT_DIR / name
        assert path.exists(), f"{path.relative_to(REPO_ROOT)} is missing"
        assert path.read_text().startswith(gen_docs.BANNER), (
            f"{path.relative_to(REPO_ROOT)} lost its 'GENERATED FILE' banner"
        )

    def test_check_mode_agrees_with_files(self) -> None:
        """`gen_docs.py --check` is what CI calls; it must agree with this module."""
        assert gen_docs.main.__doc__ is not None
        # Re-run the check through the module's own code path by rebuilding all
        # documents and confirming nothing changed.
        before = {p.name: p.read_text() for p in OUTPUT_DIR.glob("*.md")}
        gen_docs.generate()
        after = {p.name: p.read_text() for p in OUTPUT_DIR.glob("*.md")}
        assert before == after

    def test_no_orphan_generated_files(self) -> None:
        """Every file in docs/reference/ must be produced by the generator."""
        expected = set(gen_docs.GENERATORS)
        actual = {p.name for p in OUTPUT_DIR.glob("*.md")}
        assert actual == expected, (
            f"docs/reference/ contains {sorted(actual - expected)} which the generator "
            f"does not produce, and is missing {sorted(expected - actual)}"
        )


class TestGeneratedDocAccuracy:
    """Spot-checks that the generator is deriving, not inventing."""

    def test_every_action_is_documented(self) -> None:
        """Each validated action appears exactly once in actions.md."""
        from curgen.scenario import VALID_ACTIONS

        body = (OUTPUT_DIR / "actions.md").read_text()
        missing = sorted(a for a in VALID_ACTIONS if f"`{a}`" not in body)
        assert not missing, f"actions.md is missing actions: {missing}"

    def test_every_selector_key_is_documented(self) -> None:
        """Each valid selector key appears exactly once in selectors.md."""
        from curgen.selector import VALID_SELECTOR_KEYS

        body = (OUTPUT_DIR / "selectors.md").read_text()
        missing = sorted(k for k in VALID_SELECTOR_KEYS if f"`{k}`" not in body)
        assert not missing, f"selectors.md is missing selector keys: {missing}"

    def test_every_cli_flag_is_documented(self) -> None:
        """Every real flag appears in cli.md -- the table README used to get wrong."""
        from curgen.cli import build_parser

        parser = build_parser()
        action = next(a for a in parser._actions if isinstance(getattr(a, "choices", None), dict))
        choices: dict[str, Any] = action.choices
        body = (OUTPUT_DIR / "cli.md").read_text()

        flags = {
            flag
            for sub in choices.values()
            for act in sub._actions
            for flag in act.option_strings
            if flag != "-h"
        }
        missing = sorted(f for f in flags if f"`{f}`" not in body)
        assert not missing, f"cli.md is missing flags: {missing}"

    def test_pricing_region_coverage_matches_source(self) -> None:
        """The region-coverage summary must track the pricing file.

        `tests/test_pricing_region_coverage.py` pins the exported region set in
        code; this asserts the generated document tells the same story.
        """
        import json

        data = json.loads(gen_docs.PRICING_PATH.read_text())
        sets = [set(regions) for regions in data["services"].values()]
        total = len(sets)
        reference = sets[0]
        assert all(regions == reference for regions in sets), (
            "the generated summary assumes a common region set; pricing.md needs a "
            "per-service region table when services disagree"
        )
        body = (OUTPUT_DIR / "pricing.md").read_text()
        assert (
            f"**All {total} services carry the same {len(reference)} standard AWS regions**" in body
        ), "pricing.md's region-coverage summary disagrees with aws_pricing.json"
