"""A run's output does not depend on PYTHONHASHSEED.

The same scenario and seed must produce byte-identical files whatever the interpreter's
string-hash seed, because set iteration order for strings follows their hashes.
`PYTHONHASHSEED` can only be set before interpreter start, so each seed runs the CLI in its
own subprocess. Seeds are fixed for reproducibility; the rest of the
suite runs under whatever random seed its interpreter picks.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table

# Differ in the low bits, where CPython's string hash mixing diverges most. 0 turns hash
# randomization off.
HASH_SEEDS = ["0", "1", "31337"]

SCENARIOS = Path(__file__).parent.parent / "scenarios"


def _run(scenario: Path, hash_seed: str, out: Path, *flags: str) -> Path:
    """Run the scenario under one hash seed; return its run directory."""
    command = [sys.executable, "-m", "curgen.cli", "run", "--scenario", str(scenario)]
    subprocess.run(
        [*command, "--output", str(out), "--quiet", "--no-progress", "--focus", *flags],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        check=True,
        capture_output=True,
    )
    (run_dir,) = out.iterdir()
    return run_dir


def _digests(run_dir: Path) -> dict[str, str]:
    return {
        str(path.relative_to(run_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in run_dir.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize(
    ("scenario", "flags", "line_item_types"),
    [
        pytest.param("archetypes/mid_size_saas.yaml", ["--days", "2"], {"Usage"}, id="churn"),
        # Allocation iterates over plans and reservations shared between accounts.
        pytest.param(
            "teaching/consolidated_commitments.yaml",
            [],
            {"DiscountedUsage", "SavingsPlanCoveredUsage", "SavingsPlanNegation"},
            id="commitments",
        ),
        # Instances are matched to reservations, and reservations to pools.
        pytest.param(
            "teaching/capacity_reservations.yaml",
            [],
            {"DiscountedUsage", "Usage"},
            id="capacity-reservations",
        ),
        # Snapshots are tracked by their source volume.
        pytest.param("teaching/ebs_snapshots.yaml", [], {"Usage"}, id="ebs-snapshots"),
        # Cost category labels and Bedrock callers are looked up by value.
        pytest.param(
            "teaching/cost_categories.yaml", [], {"Usage", "Credit", "Tax"}, id="cost-categories"
        ),
    ],
)
def test_output_identical_across_hash_seeds(
    tmp_path: Path, scenario: str, flags: list[str], line_item_types: set[str]
) -> None:
    runs = {
        seed: _run(SCENARIOS / scenario, seed, tmp_path / f"seed-{seed}", *flags)
        for seed in HASH_SEEDS
    }
    reference = _digests(runs["0"])
    assert {Path(name).parts[0] for name in reference} >= {"cur2", "focus", "ground_truth"}
    types = read_cur2_table(runs["0"]).column("line_item_line_item_type").to_pylist()
    assert line_item_types <= set(types)
    for seed, run_dir in runs.items():
        assert _digests(run_dir) == reference, f"PYTHONHASHSEED={seed} differs from seed 0"
