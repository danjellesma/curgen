"""A run's output does not depend on PYTHONHASHSEED.

The same scenario and seed must produce byte-identical CUR 2.0, ground truth and
manifest whatever the interpreter's string-hash seed, because set iteration order
for strings follows their hashes. `PYTHONHASHSEED` can only be set before
interpreter start, so each seed runs the CLI in its own subprocess. Seeds are fixed
for reproducibility; CI also runs the whole suite under a random seed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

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


# ---------------------------------------------------------------------------
# Commitment allocation + CUR 2.0 rendering
# ---------------------------------------------------------------------------

#: The consolidated-billing teaching scenario: 96 hours, four accounts, a shared
#: regional RI (with the overflow into Staging), an isolated Compute plan and a
#: shared Compute plan. Its committed rows are the ones whose order used to be
#: vulnerable: allocation iterates plans and commitments, and the day rollup
#: groups rows in Polars, so any hash-order leak into either would show up as a
#: differing ``identity_line_item_id`` sequence.
_COMMITMENT_SCENARIO_PATH = str(
    (
        Path(__file__).parent.parent / "scenarios" / "teaching" / "consolidated_commitments.yaml"
    ).resolve()
)

#: Runs the scenario in a fresh interpreter and prints one JSON object: a
#: SHA-256 over every CUR row's canonical text (in file order) plus the counts
#: that prove the run was not a commitment-free no-op.
_COMMITMENT_PROBE = textwrap.dedent(
    """
    import hashlib
    import json
    import tempfile
    from collections import Counter
    from pathlib import Path

    from curgen.cur2_files import read_cur2_table
    from curgen.director import FluxDirector
    from curgen.observers.cur2 import CUR2Observer
    from curgen.scenario import load_scenario

    SCENARIO_PATH = %r
    STAGING_ACCOUNT = "300000000000"

    scenario = load_scenario(SCENARIO_PATH)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        director = FluxDirector(
            scenario=scenario, output_dir=out, scenario_path=SCENARIO_PATH
        )
        director.add_observer(
            CUR2Observer(
                output_dir=out,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.run()
        rows = read_cur2_table(out).to_pylist()

    def canonical(row):
        # File order is the contract: the digest mixes identity_line_item_id,
        # so a swapped row changes it even when the multiset of rows does not.
        return "\\x1f".join(
            (
                row["identity_line_item_id"],
                row["line_item_line_item_type"],
                row["line_item_resource_id"] or "",
                row["line_item_usage_account_id"],
                row["line_item_usage_start_date"].isoformat(),
                row["line_item_usage_type"],
                repr(float(row["line_item_unblended_cost"])),
                row["reservation_reservation_a_r_n"] or "",
                row["savings_plan_savings_plan_a_r_n"] or "",
                repr(float(row["pricing_public_on_demand_cost"])),
            )
        )

    text = "\\n".join(canonical(row) for row in rows)
    types = Counter(row["line_item_line_item_type"] for row in rows)
    arns = sorted(
        {
            row["reservation_reservation_a_r_n"]
            or row["savings_plan_savings_plan_a_r_n"]
            for row in rows
        }
        - {None}
    )
    print(
        json.dumps(
            {
                "digest": hashlib.sha256(text.encode()).hexdigest(),
                "rows": len(rows),
                "DiscountedUsage": types["DiscountedUsage"],
                "SavingsPlanCoveredUsage": types["SavingsPlanCoveredUsage"],
                "SavingsPlanNegation": types["SavingsPlanNegation"],
                "arns": arns,
                "staging_discounted_usage": sum(
                    1
                    for row in rows
                    if row["line_item_usage_account_id"] == STAGING_ACCOUNT
                    and row["line_item_line_item_type"] == "DiscountedUsage"
                ),
            },
            sort_keys=True,
        )
    )
    """
) % (_COMMITMENT_SCENARIO_PATH,)


def _commitment_digest_under(seed: str) -> dict[str, Any]:
    """Run the commitment probe with PYTHONHASHSEED pinned to ``seed``."""
    env = {**os.environ, "PYTHONHASHSEED": seed}
    result = subprocess.run(
        [sys.executable, "-c", _COMMITMENT_PROBE],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def commitment_digests() -> dict[str, dict[str, Any]]:
    """One probe result per hash seed, shared by the commitment tests.

    Running the 96-hour teaching scenario three times takes a few seconds (it is
    well under the ~90 s budget), so the probe uses the real scenario rather
    than a hand-built compact one.
    """
    return {seed: _commitment_digest_under(seed) for seed in HASH_SEEDS}


class TestHashSeedIndependentCommitments:
    """RI/SP allocation and CUR 2.0 rendering must not depend on PYTHONHASHSEED."""

    def test_cur2_rows_identical_across_hash_seeds(
        self, commitment_digests: dict[str, dict[str, Any]]
    ) -> None:
        """Every seed renders the same rows, in the same order."""
        digests = {seed: payload["digest"] for seed, payload in commitment_digests.items()}
        row_counts = {seed: payload["rows"] for seed, payload in commitment_digests.items()}
        assert len(set(digests.values())) == 1, (
            f"CUR 2.0 rows differ across PYTHONHASHSEED {HASH_SEEDS}: {digests}"
        )
        assert len(set(row_counts.values())) == 1, row_counts
        assert next(iter(row_counts.values())) > 0

    def test_probe_exercises_ri_and_shared_savings_plans(
        self, commitment_digests: dict[str, dict[str, Any]]
    ) -> None:
        """The digests are not vacuous: they cover RI and SP sharing.

        A probe that silently rendered on-demand only would pass the cross-seed
        comparison too, so pin what it actually saw: RI-covered rows, Savings
        Plan covered rows (and their negations), at least the RI plus one plan
        ARN, and RI overflow into the Staging member account -- the shared-RI
        behaviour this scenario exists to teach.
        """
        payload = commitment_digests[HASH_SEEDS[0]]
        assert payload["DiscountedUsage"] > 0
        assert payload["SavingsPlanCoveredUsage"] > 0
        assert payload["SavingsPlanNegation"] > 0
        assert len(payload["arns"]) >= 2
        assert payload["staging_discounted_usage"] > 0
