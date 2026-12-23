"""Guard the generated documentation under ``docs/reference/``.

The reference docs are derived from machine-readable sources (the argparse
parsers, the action vocabulary, the selector vocabulary, the pricing JSON and the
pinned schemas), so they must be regenerated when a source changes. This module
makes drift fail a test rather than reach a reader.

If this test fails, do **not** edit the file under ``docs/reference/``. Run::

    uv run python scripts/gen_docs.py

and commit the result.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from curgen.cli import build_parser
from curgen.scenario import VALID_ACTIONS
from curgen.selector import VALID_SELECTOR_KEYS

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
    def test_reference_doc_is_up_to_date(
        self, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Generated into a temporary directory, so a stale file is reported, not repaired."""
        monkeypatch.setattr(gen_docs, "OUTPUT_DIR", tmp_path)
        gen_docs.GENERATORS[name]()
        generated = (tmp_path / name).read_text()
        assert generated.startswith(gen_docs.BANNER)
        assert (OUTPUT_DIR / name).read_text() == generated, (
            f"docs/reference/{name} is stale. Run: uv run python scripts/gen_docs.py, "
            "then commit the result."
        )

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

    @pytest.mark.parametrize(
        ("name", "vocabulary"),
        [("actions.md", VALID_ACTIONS), ("selectors.md", VALID_SELECTOR_KEYS)],
    )
    def test_every_name_is_documented(self, name: str, vocabulary: frozenset[str]) -> None:
        body = (OUTPUT_DIR / name).read_text()
        assert [word for word in sorted(vocabulary) if f"`{word}`" not in body] == []

    def test_every_cli_flag_is_documented(self) -> None:
        """Every flag of every subcommand appears in cli.md."""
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
