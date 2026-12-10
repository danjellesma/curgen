"""Shared helpers for the FOCUS conformance and column-coverage suites.

Both suites describe the post-Phase-1 target state and run the same scenario matrix through
``curgen run --focus`` in a subprocess, exactly as ``tests/test_cli_focus.py``
does. Keeping the runner here avoids duplicating the subprocess contract (and
the output-path conventions) across the two modules. A plain ``--focus`` writes
the latest spec version, v1.5.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa

from curgen.focus_files import focus_parquet_files, read_focus_table

PROJECT_ROOT = Path(__file__).parent.parent
FOCUS_FILENAME = "curgen-focus-v1_5.parquet"

FULL_LIFECYCLE_SCENARIO = PROJECT_ROOT / "scenarios" / "teaching" / "full_lifecycle_test.yaml"
CONSOLIDATED_BILLING_SCENARIO = (
    PROJECT_ROOT / "scenarios" / "teaching" / "consolidated_billing.yaml"
)

SCENARIOS: dict[str, Path] = {
    "full_lifecycle": FULL_LIFECYCLE_SCENARIO,
    "consolidated_billing": CONSOLIDATED_BILLING_SCENARIO,
}


@dataclass(frozen=True)
class FocusDataset:
    """FOCUS Parquet from one scenario run: the Arrow table plus Python rows."""

    table: pa.Table
    rows: list[dict[str, Any]]

    @property
    def column_names(self) -> list[str]:
        """Column order as emitted in the Parquet file."""
        return self.table.schema.names


def run_focus_scenario(scenario: Path, output_dir: Path, *extra: str) -> Path:
    """Run one scenario with ``--focus`` and return the timestamped run directory.

    Args:
        scenario: Scenario YAML to simulate.
        output_dir: Directory that receives the timestamped run directory.
        *extra: Extra CLI arguments, e.g. ``--focus-version 1.4``.

    Returns:
        The single run directory created under ``output_dir``.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(scenario),
            "--output",
            str(output_dir),
            "--no-ground-truth",
            "--focus",
            *extra,
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [entry for entry in output_dir.iterdir() if entry.is_dir()]
    return run_dir


def read_focus_dataset(run_dir: Path) -> FocusDataset:
    """Read a run's FOCUS Parquet partitions into an Arrow table and Python rows.

    Args:
        run_dir: Timestamped run directory returned by :func:`run_focus_scenario`.

    Returns:
        The emitted table (every monthly partition concatenated) together with
        its ``to_pylist()`` representation.
    """
    files = focus_parquet_files(run_dir)
    assert files, "run produced no FOCUS Parquet partitions"
    assert all(path.name == FOCUS_FILENAME for path in files), files
    table = read_focus_table(run_dir)
    return FocusDataset(table=table, rows=table.to_pylist())
