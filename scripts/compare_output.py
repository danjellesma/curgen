#!/usr/bin/env python3
"""Check that a change leaves CURGen's output byte for byte the same.

The golden tests cover two scenarios. This runs many more, once with the code in the working
tree and once with the code of a base commit, and compares every file the two runs write. Use it
for a refactor or a speedup, where any difference is a bug, and for an intended output change, to
see exactly which scenarios and columns it reaches.

Both sides run the working tree's scenario files, each against its own code, pricing and schemas.
Nothing is stored: the base is extracted from git into a temporary directory.

Usage:
    uv run python scripts/compare_output.py                      # against origin/main
    uv run python scripts/compare_output.py --base HEAD~1
    uv run python scripts/compare_output.py savings spot         # scenario names containing these
    uv run python scripts/compare_output.py --all                # larger scenarios too (slow)

Exits 0 when all output matches, 1 when something differs or a run fails, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import multiprocessing
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Scenario folders run by default: small, and between them they use every action.
DEFAULT_FOLDERS = (
    "scenarios/teaching",
    "scenarios/templates",
    "tests/fixtures/output_comparison",
)
#: Folders ``--all`` adds. ``scenarios/scale`` is left out: it adds volume, not coverage.
LARGE_FOLDERS = ("scenarios/presets", "scenarios/archetypes", "scenarios")
#: YAML files in those folders that are not scenarios.
NOT_SCENARIOS = frozenset({"catalog.yaml"})

#: What a base commit needs to run: its code and the data files that code reads.
BASE_PATHS = ("src", "pricing", "schemas")

_FOCUS_VERSIONS = ("1.2", "1.4", "1.5")
#: Output settings each scenario runs with. Each reaches rendering code the others do not.
VARIANTS: dict[str, dict[str, Any]] = {
    "hourly": {"focus_versions": _FOCUS_VERSIONS, "restated_bill": True},
    "daily": {
        "focus_versions": _FOCUS_VERSIONS,
        "cur_granularity": "daily",
        "focus_granularity": "daily",
    },
    "split": {
        "focus_versions": _FOCUS_VERSIONS,
        "fidelity": "aggregated",
        "split_cost_allocation": True,
    },
}

#: Differing files described per run before the rest are only counted.
MAX_FILES_SHOWN = 6
#: Characters of a differing value to print.
MAX_VALUE_WIDTH = 160
#: Peak memory of a run is a few hundred MB, so the default does not use every CPU of a big machine.
MAX_DEFAULT_WORKERS = 8


@dataclass(frozen=True)
class Case:
    """One scenario run with one set of output settings."""

    scenario: Path
    variant: str

    @property
    def name(self) -> str:
        """A short label, unique within a run of this script."""
        return f"{self.scenario.parent.name}/{self.scenario.stem} [{self.variant}]"


def find_scenarios(patterns: Sequence[str] = (), *, include_large: bool = False) -> list[Path]:
    """List the scenario files to run.

    Args:
        patterns: Keep only scenarios whose ``folder/name`` contains one of these. Empty keeps all.
        include_large: Add the presets, archetypes and other long scenarios.

    Returns:
        Scenario paths in a stable order.
    """
    folders = (*DEFAULT_FOLDERS, *LARGE_FOLDERS) if include_large else DEFAULT_FOLDERS
    found = [
        path
        for folder in folders
        for path in sorted((REPO_ROOT / folder).glob("*.yaml"))
        if path.name not in NOT_SCENARIOS
    ]
    if not patterns:
        return found
    return [p for p in found if any(text in f"{p.parent.name}/{p.stem}" for text in patterns)]


def extract_base(ref: str, target: Path) -> None:
    """Extract a commit's code and data files into ``target``.

    Args:
        ref: Any git revision.
        target: An existing empty directory.

    Raises:
        ValueError: If git cannot resolve ``ref`` or read it.
    """
    result = subprocess.run(
        ["git", "archive", "--format=tar", ref, "--", *BASE_PATHS],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"cannot read {ref!r} from git: {result.stderr.decode().strip()}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        archive.extractall(target, filter="data")


def _use_tree(tree: str) -> None:
    """Prepare a worker process to import ``curgen`` from ``tree``.

    The environment has ``curgen`` installed in editable mode, so without the check a wrong path
    would silently compare the working tree with itself.
    """
    os.environ.pop("CURGEN_DATA_DIR", None)
    source = Path(tree).resolve() / "src"
    sys.path.insert(0, str(source))
    logging.disable(logging.CRITICAL)
    import curgen

    if not Path(curgen.__file__).resolve().is_relative_to(source):
        raise RuntimeError(f"imported curgen from {curgen.__file__}, not from {source}")


def _run_case(scenario: str, settings: dict[str, Any], output: str) -> str | None:
    """Run one scenario in a worker process.

    Returns:
        ``None`` on success, else why the run failed.
    """
    from curgen.cli import run_simulation

    messages = io.StringIO()
    try:
        with contextlib.redirect_stdout(messages), contextlib.redirect_stderr(messages):
            code = run_simulation(scenario, output, quiet=True, progress=False, jobs=2, **settings)
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    return None if code == 0 else (messages.getvalue().strip() or f"exit code {code}")


def _run_files(output: Path) -> dict[str, Path]:
    """Map a run's output files to their paths inside its timestamped run directory."""
    return {
        path.relative_to(run_dir).as_posix(): path
        for run_dir in output.iterdir()
        for path in run_dir.rglob("*")
        if path.is_file()
    }


def _short(value: object) -> str:
    text = str(value)
    return text if len(text) <= MAX_VALUE_WIDTH else f"{text[:MAX_VALUE_WIDTH]}..."


def _describe_parquet(base: Path, head: Path) -> str:
    """Say how two Parquet files' contents differ."""
    import pyarrow.parquet as pq

    # Read through file objects: given a path, pyarrow adds a BILLING_PERIOD column from it.
    with base.open("rb") as left_file, head.open("rb") as right_file:
        left, right = pq.read_table(left_file), pq.read_table(right_file)
    if left.schema.names != right.schema.names:
        removed = sorted(set(left.schema.names) - set(right.schema.names))
        added = sorted(set(right.schema.names) - set(left.schema.names))
        return f"columns differ: removed {removed}, added {added}" + (
            "" if removed or added else " (order changed)"
        )
    if left.num_rows != right.num_rows:
        return f"{left.num_rows} rows -> {right.num_rows} rows"
    changed = [name for name in left.schema.names if not left[name].equals(right[name])]
    if not changed:
        return "same rows; only the file layout or metadata differs"
    name = changed[0]
    pairs = zip(left[name].to_pylist(), right[name].to_pylist(), strict=True)
    detail = next(
        (
            f"; {name}, row {row}: {_short(old)} -> {_short(new)}"
            for row, (old, new) in enumerate(pairs)
            if old != new
        ),
        f"; {name} changed type or holds NaN",
    )
    return f"{len(changed)} columns differ ({', '.join(changed[:8])}){detail}"


def _describe_text(base: Path, head: Path) -> str:
    """Say where two text files first differ."""
    left = base.read_text(encoding="utf-8").splitlines()
    right = head.read_text(encoding="utf-8").splitlines()
    for number, (old, new) in enumerate(zip(left, right, strict=False), start=1):
        if old != new:
            at = next((i for i, (a, b) in enumerate(zip(old, new, strict=False)) if a != b), 0)
            start = max(0, at - 40)
            return f"line {number}: {_short(old[start:])} -> {_short(new[start:])}"
    return f"{len(left)} lines -> {len(right)} lines"


def compare_outputs(base: Path, head: Path) -> list[str]:
    """Compare every file two runs wrote.

    Args:
        base: Output directory of the base run, holding one run directory.
        head: Output directory of the working tree's run.

    Returns:
        One line per difference; empty when the runs match byte for byte.
    """
    left, right = _run_files(base), _run_files(head)
    differences = [f"{name}: no longer written" for name in sorted(left.keys() - right.keys())]
    differences += [f"{name}: new file" for name in sorted(right.keys() - left.keys())]
    for name in sorted(left.keys() & right.keys()):
        if left[name].read_bytes() == right[name].read_bytes():
            continue
        describe = _describe_parquet if name.endswith(".parquet") else _describe_text
        differences.append(f"{name}: {describe(left[name], right[name])}")
    if not left and not right:
        differences.append("neither run wrote any files")
    return differences


def _check_case(outputs: dict[str, Path], runs: dict[str, Future[str | None]]) -> list[str]:
    """Wait for a case's two runs and return what differs."""
    failures = {side: run.result() for side, run in runs.items()}
    if failed := [f"{side} run failed: {why}" for side, why in failures.items() if why]:
        return failed
    return compare_outputs(outputs["base"], outputs["head"])


def compare_trees(base_tree: Path, cases: Sequence[Case], work: Path, workers: int) -> int:
    """Run every case on both trees, printing the differences as they are found.

    Args:
        base_tree: Directory holding the base commit's ``src``, ``pricing`` and ``schemas``.
        cases: The runs to compare.
        work: Scratch directory. Each case's output is deleted once compared.
        workers: Simulations to run at once.

    Returns:
        How many cases differ or failed.
    """
    # Each side needs its own processes, because a process can import only one ``curgen``.
    # Spawned, not forked: Polars' thread pool does not survive a fork.
    spawn = multiprocessing.get_context("spawn")
    trees = {"base": base_tree, "head": REPO_ROOT}
    pools = {
        side: ProcessPoolExecutor(
            max_workers=max(1, workers // 2),
            mp_context=spawn,
            initializer=_use_tree,
            initargs=(str(tree),),
        )
        for side, tree in trees.items()
    }
    different = 0
    try:
        pending: list[tuple[Case, dict[str, Path], dict[str, Future[str | None]]]] = []
        for index, case in enumerate(cases):
            outputs = {side: work / str(index) / side for side in trees}
            runs = {
                side: pools[side].submit(
                    _run_case, str(case.scenario), VARIANTS[case.variant], str(outputs[side])
                )
                for side in trees
            }
            pending.append((case, outputs, runs))
        for index, (case, outputs, runs) in enumerate(pending):
            differences = _check_case(outputs, runs)
            shutil.rmtree(work / str(index), ignore_errors=True)
            if not differences:
                continue
            different += 1
            print(f"\n{case.name}")
            for line in differences[:MAX_FILES_SHOWN]:
                print(f"  {line}")
            if len(differences) > MAX_FILES_SHOWN:
                print(f"  ... and {len(differences) - MAX_FILES_SHOWN} more files")
            sys.stdout.flush()
    finally:
        for pool in pools.values():
            pool.shutdown(cancel_futures=True)
    return different


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare CURGen's output between the working tree and a base commit."
    )
    parser.add_argument(
        "patterns", nargs="*", help="only run scenarios whose folder/name contains one of these"
    )
    parser.add_argument(
        "--base", default="origin/main", help="git revision to compare with (default: %(default)s)"
    )
    parser.add_argument(
        "--variant", action="append", choices=sorted(VARIANTS), help="only run these settings"
    )
    parser.add_argument(
        "--all", action="store_true", help="also run the presets, archetypes and other long ones"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(os.cpu_count() or 1, MAX_DEFAULT_WORKERS),
        help="simulations to run at once (default: %(default)s)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the comparison and return the exit code."""
    args = _build_parser().parse_args(argv)
    scenarios = find_scenarios(args.patterns, include_large=args.all)
    if not scenarios:
        print(f"No scenario matches {args.patterns}", file=sys.stderr)
        return 2
    cases = [Case(path, variant) for path in scenarios for variant in args.variant or VARIANTS]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="curgen-compare-") as tmp:
        base_tree = Path(tmp) / "base"
        base_tree.mkdir()
        try:
            extract_base(args.base, base_tree)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 2
        print(f"Comparing {len(cases)} runs with {args.base}...", flush=True)
        different = compare_trees(base_tree, cases, Path(tmp) / "runs", args.workers)
    seconds = time.monotonic() - started
    if different:
        print(f"\n{different} of {len(cases)} runs differ from {args.base} ({seconds:.0f}s)")
        return 1
    print(f"All {len(cases)} runs match {args.base} byte for byte ({seconds:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
