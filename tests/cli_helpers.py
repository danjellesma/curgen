"""Run the CLI in-process, the way a shell would see it.

Starting an interpreter for each command costs more than most of the runs under test.
"""

from __future__ import annotations

import io
import json
import logging
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from curgen import cli

TEACHING_DIR = Path(__file__).resolve().parent.parent / "scenarios" / "teaching"


@dataclass(frozen=True)
class CLIResult:
    """Exit code and captured streams of one command."""

    code: int
    out: str
    err: str


def run_cli(*args: str | Path) -> CLIResult:
    """Run ``curgen ARGS``; argparse's exit becomes an exit code.

    ``curgen run`` replaces the root logging handlers with one bound to the captured
    stderr, so they are put back for the tests that follow.
    """
    out, err = io.StringIO(), io.StringIO()
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main([str(arg) for arg in args])
            except SystemExit as exit_:
                code = exit_.code if isinstance(exit_.code, int) else 1
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
    return CLIResult(code, out.getvalue(), err.getvalue())


def simulate(scenario: Path, output: Path, *flags: str) -> Path:
    """Run a scenario that must succeed; return its run directory."""
    result = run_cli("run", "--scenario", scenario, "--output", output, "-q", *flags)
    assert result.code == 0, result.err
    (run_dir,) = output.iterdir()
    return run_dir


def read_manifest(run_dir: Path) -> dict[str, Any]:
    """The run's ``manifest.json``."""
    loaded: dict[str, Any] = json.loads((run_dir / "manifest.json").read_text())
    return loaded


def write_scenario(path: Path, base: dict[str, Any] | Path, **sections: Any) -> Path:
    """Write a scenario, given as a dict or an existing file, with top-level sections replaced."""
    content = yaml.safe_load(base.read_text()) if isinstance(base, Path) else base
    path.write_text(yaml.safe_dump({**content, **sections}, sort_keys=False))
    return path
