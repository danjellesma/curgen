"""A run's output does not depend on PYTHONHASHSEED.

The same scenario and seed must produce byte-identical CUR 2.0, ground truth and
manifest whatever the interpreter's string-hash seed, because set iteration order
for strings follows their hashes. `PYTHONHASHSEED` can only be set before
interpreter start, so each seed runs the CLI in its own subprocess. Seeds are fixed
for reproducibility; CI also runs the whole suite under a random seed.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

# Differ in the low bits, where CPython's string hash mixing diverges most. Includes
# 0, which CI pins, so a CI-only failure is distinguishable from a local one.
HASH_SEEDS = ["0", "1", "31337"]

# Stochastic churn, anomalies and several services, cut to two days to stay fast.
SCENARIO = Path(__file__).parent.parent / "scenarios" / "archetypes" / "mid_size_saas.yaml"


def _run_digests(hash_seed: str, out: Path) -> dict[str, str]:
    """Run the scenario under one hash seed; return {relative path: sha256} of its output."""
    subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(SCENARIO),
            "--days",
            "2",
            "--output",
            str(out),
            "--quiet",
            "--no-progress",
        ],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        check=True,
        capture_output=True,
    )
    (run_dir,) = out.iterdir()
    return {
        str(path.relative_to(run_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }


def test_output_identical_across_hash_seeds(tmp_path: Path) -> None:
    runs = {seed: _run_digests(seed, tmp_path / f"seed-{seed}") for seed in HASH_SEEDS}
    reference = runs[HASH_SEEDS[0]]

    assert any(name.endswith(".parquet") for name in reference), reference
    assert any(name.startswith("ground_truth/") for name in reference), reference
    for seed, digests in runs.items():
        assert digests == reference, f"output under PYTHONHASHSEED={seed} differs from seed 0"
