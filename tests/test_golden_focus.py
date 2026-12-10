"""Golden regression fixture for FOCUS output.

The FOCUS counterpart of ``tests/test_golden.py``. A committed FOCUS run of
``scenarios/teaching/reserved_instances.yaml`` (seed 42, 96 hours) is compared
against a fresh run, row by row, and a reviewable text sidecar
(``focus_summary.json``) is held to account beside it.

The scenario was chosen because it is the shipped scenario that produces every
charge shape FOCUS renders today: on-demand ``Usage``, commitment-covered
(``Used``) and ``Unused`` usage, recurring commitment fees and a one-time
upfront ``Purchase``, across EC2 and RDS. A change to any of them moves a
``by_charge_shape`` bucket in the sidecar.

Parquet is compared by logical row content, never by bytes: pyarrow version
bumps, compression and row-group boundaries change the encoded bytes without
changing the data. The emitted schema is asserted by ``test_focus_observer.py``
and not re-checked here.

HOW TO UPDATE THE GOLDEN FOCUS FIXTURE
======================================

Only regenerate deliberately, in a commit of its own, when a FOCUS output change
is intended:

    uv run pytest tests/test_golden_focus.py --regen-golden-focus

This replaces ``tests/golden/focus/focus/`` and ``focus_summary.json`` with the
output of a fresh run, then runs the assertions against them. Read the
``focus_summary.json`` diff and quote it in the commit message: it names the
service, date or charge shape whose rows or cost moved. If the sidecar diff is
empty, the regeneration changed nothing and should not be committed.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Generator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.focus_files import (
    FOCUS_DIRNAME,
    focus_filename,
    focus_parquet_files,
    read_focus_table,
)
from curgen.observers.focus import FocusObserver
from curgen.scenario import load_scenario
from curgen.schemas import focus_schema

from .golden_focus_summary import (
    BUCKET_COSTS,
    FOCUS_SECTIONS,
    summarize_focus,
)
from .golden_summary import diff_summaries, render_summary

#: Every test reads the committed fixture, so the fresh run (which rewrites the
#: fixture under ``--regen-golden-focus``) must happen before any of them.
pytestmark = pytest.mark.usefixtures("fresh_run")

GOLDEN_FOCUS_DIR = Path(__file__).parent / "golden" / "focus"
SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "reserved_instances.yaml"
GOLDEN_SIDECAR = GOLDEN_FOCUS_DIR / "focus_summary.json"

#: Subdirectories of ``focus/`` that make up the fixture. The thinness README
#: the observer also writes is documentation, not data, and is left out.
_FIXTURE_SUBDIRS = ("data", "metadata")

#: Charge shapes the fixture exists to pin, as
#: ``(ChargeCategory, ChargeFrequency, CommitmentDiscountStatus)``.
REQUIRED_CHARGE_SHAPES = frozenset(
    {
        ("Usage", "Usage-Based", "(none)"),
        ("Usage", "Usage-Based", "Used"),
        ("Usage", "Usage-Based", "Unused"),
        ("Purchase", "Recurring", "(none)"),
        ("Purchase", "One-Time", "(none)"),
    }
)


def run_focus_to_directory(output_dir: Path) -> None:
    """Run the golden scenario with only a FOCUS observer attached."""
    scenario = load_scenario(str(SCENARIO_PATH))
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=str(SCENARIO_PATH),
    )
    director.add_observer(
        FocusObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()


def _write_fixture(fresh_run: Path) -> None:
    """Replace the committed fixture and sidecar with a fresh run's output."""
    target = GOLDEN_FOCUS_DIR / FOCUS_DIRNAME
    shutil.rmtree(target, ignore_errors=True)
    for subdir in _FIXTURE_SUBDIRS:
        shutil.copytree(fresh_run / FOCUS_DIRNAME / subdir, target / subdir)
    GOLDEN_SIDECAR.write_text(render_summary(summarize_focus(fresh_run)))


@pytest.fixture(scope="module")
def fresh_run(request: pytest.FixtureRequest) -> Generator[Path]:
    """Run the golden scenario once per module, regenerating the fixture if asked."""
    with tempfile.TemporaryDirectory() as tmpdir:
        output = Path(tmpdir)
        run_focus_to_directory(output)
        if request.config.getoption("--regen-golden-focus"):
            _write_fixture(output)
        yield output


def _load_committed_sidecar() -> dict[str, Any]:
    if not GOLDEN_SIDECAR.exists():
        pytest.fail(
            f"Golden FOCUS sidecar missing: {GOLDEN_SIDECAR}\n"
            "Regenerate with `uv run pytest tests/test_golden_focus.py --regen-golden-focus`."
        )
    summary: dict[str, Any] = json.loads(GOLDEN_SIDECAR.read_text())
    return summary


def _sort_key(row: dict[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(row[column])
        for column in (
            "InvoiceDetailId",
            "ChargePeriodStart",
            "ResourceId",
            "ChargeCategory",
            "SkuPriceId",
            "CommitmentDiscountId",
        )
    )


def _fail_on(differences: list[str], header: str) -> None:
    if differences:
        pytest.fail(
            header
            + "\n"
            + "\n".join(f"  {line}" for line in differences)
            + "\nIf the change is intended, regenerate with "
            "`uv run pytest tests/test_golden_focus.py --regen-golden-focus` "
            "and quote this diff in the commit message."
        )


class TestGoldenFocusFixture:
    """The committed fixture is a well-formed FOCUS run that covers every charge shape."""

    def test_fixture_exists(self) -> None:
        files = focus_parquet_files(GOLDEN_FOCUS_DIR)
        assert [path.relative_to(GOLDEN_FOCUS_DIR).as_posix() for path in files] == [
            f"focus/data/BILLING_PERIOD=2024-01/{focus_filename('1.5')}"
        ]

    def test_fixture_has_the_pinned_schema(self) -> None:
        assert read_focus_table(GOLDEN_FOCUS_DIR).schema.equals(focus_schema())

    def test_fixture_covers_every_charge_shape(self) -> None:
        shapes = {
            (row["category"], row["frequency"], row["commitment_status"])
            for row in _load_committed_sidecar()["by_charge_shape"]
        }
        missing = REQUIRED_CHARGE_SHAPES - shapes
        assert not missing, f"golden FOCUS fixture no longer covers {sorted(missing)}"

    def test_manifest_row_count_matches_data(self) -> None:
        (manifest_path,) = (GOLDEN_FOCUS_DIR / FOCUS_DIRNAME / "metadata").rglob("*.json")
        manifest = json.loads(manifest_path.read_text())
        assert manifest["rowCount"] == read_focus_table(GOLDEN_FOCUS_DIR).num_rows


class TestGoldenFocusSidecar:
    """The sidecar matches both the committed Parquet and a fresh run."""

    def test_sidecar_matches_committed_parquet(self) -> None:
        _fail_on(
            diff_summaries(
                _load_committed_sidecar(), summarize_focus(GOLDEN_FOCUS_DIR), FOCUS_SECTIONS
            ),
            "The committed FOCUS sidecar does not match the committed Parquet, so at "
            "least one of them is stale or hand-edited:",
        )

    def test_fresh_run_matches_sidecar(self, fresh_run: Path) -> None:
        _fail_on(
            diff_summaries(_load_committed_sidecar(), summarize_focus(fresh_run), FOCUS_SECTIONS),
            "FOCUS output no longer matches the golden sidecar. Each line is one bucket "
            "that moved:",
        )

    def test_sections_add_up_to_totals(self) -> None:
        """Decimal sums are exact, so every section must equal the totals exactly."""
        summary = _load_committed_sidecar()
        totals = summary["totals"]
        for section in ("by_service_date", "by_charge_shape"):
            rows = summary[section]
            assert sum(row["rows"] for row in rows) == totals["rows"], section
            for column in BUCKET_COSTS:
                summed = sum((Decimal(row[column]) for row in rows), Decimal(0))
                assert summed == Decimal(totals[column]), (section, column)


class TestGoldenFocusRows:
    """A fresh run reproduces the committed Parquet row for row."""

    def test_fresh_run_matches_committed_rows(self, fresh_run: Path) -> None:
        expected = sorted(read_focus_table(GOLDEN_FOCUS_DIR).to_pylist(), key=_sort_key)
        actual = sorted(read_focus_table(fresh_run).to_pylist(), key=_sort_key)
        assert len(actual) == len(expected), (
            f"FOCUS row count changed: expected {len(expected)}, got {len(actual)}"
        )
        mismatches = [
            f"sorted row {index}: "
            + ", ".join(
                f"{column}: {want!r} -> {got[column]!r}"
                for column, want in want_row.items()
                if got[column] != want
            )
            for index, (want_row, got) in enumerate(zip(expected, actual, strict=True))
            if want_row != got
        ]
        _fail_on(mismatches[:20], f"{len(mismatches)} FOCUS rows differ from the fixture:")

    def test_fresh_manifest_matches_committed(self, fresh_run: Path) -> None:
        for committed in sorted((GOLDEN_FOCUS_DIR / FOCUS_DIRNAME / "metadata").rglob("*.json")):
            relative = committed.relative_to(GOLDEN_FOCUS_DIR)
            assert json.loads((fresh_run / relative).read_text()) == json.loads(
                committed.read_text()
            ), relative
