"""Opt-in conformance gate using the upstream ``focus-validator`` package.

The pinned validator supports FOCUS 1.4 only by downloading the rule set from
GitHub, and a run takes tens of seconds, so this module stays out of
``make test`` and ``make ci`` unless ``CURGEN_RUN_FOCUS_VALIDATOR=1`` is set::

    CURGEN_RUN_FOCUS_VALIDATOR=1 uv run pytest tests/test_focus_validator.py -v

The validator is deliberately not a project dependency: ``focus-validator``
pins DuckDB and Polars below the versions CURGen uses, so it runs through an
isolated ``uvx`` environment instead. ``scripts/run_focus_validator.py`` is
the entry point inside that environment.

Phase 1 fixed every Phase 0 validator failure, so the only failures the gate
tolerates are ``KNOWN_VALIDATOR_QUIRKS`` -- four 1.4 rules that are validator
bugs, not output problems (see the constant below). Both tests enforce that:
one allows only the quirks, the other asserts that no Phase 0 failure remains.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from curgen.focus_files import focus_parquet_files
from tests.focus_helpers import FULL_LIFECYCLE_SCENARIO, run_focus_scenario

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("CURGEN_RUN_FOCUS_VALIDATOR") != "1",
        reason=(
            "opt-in: set CURGEN_RUN_FOCUS_VALIDATOR=1 to run the upstream focus-validator "
            "(downloads the FOCUS 1.4 rule set and takes tens of seconds)"
        ),
    ),
]

PROJECT_ROOT = Path(__file__).parent.parent
VALIDATOR_SCRIPT = PROJECT_ROOT / "scripts" / "run_focus_validator.py"
VALIDATOR_SPEC = "focus-validator==2.2.1"

# Rules the validator's 1.4 rule set reports against CURGen's output that are not
# actionable. The first two demand PublisherName / ProviderName, which are not in
# the published 65-column FOCUS v1.4 Cost and Usage list. The last two are the
# rule set's inverted SkuPriceId conditions; they no longer fire on the current
# fixture (Phase 1 populates SkuPriceId and both pricing-currency unit prices) but
# remain listed as known 1.4 rule bugs in case a future fixture trips them. Every
# other rule must pass.
KNOWN_VALIDATOR_QUIRKS: frozenset[str] = frozenset(
    {
        "CAU-CostAndUsage-D-021-M",
        "CAU-CostAndUsage-D-038-M",
        "CAU-PricingCurrencyContractedUnitPrice-C-003-M",
        "CAU-PricingCurrencyContractedUnitPrice-C-012-C",
    }
)

# The console outputter prefixes result lines with emoji. Match the documented
# failure format and keep the full hierarchical rule ID (parent and leaf rules
# both produce a line).
FAILING_RULE = re.compile(r"(?m)^❌\s+(\S+?):\s+FAIL\b")
PASSING_RULE = re.compile(r"(?m)^✅\s+\S+?:\s+PASS\b")
RESULTS_HEADER = "=== Validation Results ==="

# Substrings the validator emits when it cannot fetch the 1.4 rule set. Without
# a cached rule file the package has no local 1.4 support, so this is a network
# problem rather than a conformance result.
DOWNLOAD_FAILURE_MARKERS = (
    "FailedDownloadError",
    "Failed to download remote rules file",
    "UnsupportedVersion",
    "ConnectionError",
    "Max retries",
    "Temporary failure in name resolution",
)

OUTPUT_TAIL_LINES = 40


@dataclass(frozen=True)
class ValidatorRun:
    """One validator invocation: failing rule IDs, pass count and raw output."""

    failing: frozenset[str]
    passed: int
    output: str


def _tail(output: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    """Return the last ``lines`` lines of validator output for assertion messages."""
    return "\n".join(output.splitlines()[-lines:])


def _failure_message(summary: str, rule_ids: frozenset[str], output: str) -> str:
    """Build an assertion message with the offending IDs and the output tail."""
    listed = "\n".join(f"  - {rule_id}" for rule_id in sorted(rule_ids))
    return f"{summary}\n{listed}\n\nValidator output (last {OUTPUT_TAIL_LINES} lines):\n{_tail(output)}"


@pytest.fixture(scope="module")
def focus_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the golden scenario once and return its first FOCUS partition file."""
    output_dir = tmp_path_factory.mktemp("focus-validator")
    # The upstream validator pins the 1.4 rule set, so validate the 1.4 file
    # even though the default output version is 1.5.
    run_dir = run_focus_scenario(FULL_LIFECYCLE_SCENARIO, output_dir, "--focus-version", "1.4")
    files = focus_parquet_files(run_dir)
    # The full-lifecycle fixture is one calendar month, so there is exactly one
    # partition; validating it validates the whole FOCUS output.
    assert len(files) == 1, files
    return files[0]


@pytest.fixture(scope="module")
def validator_run(focus_path: Path, tmp_path_factory: pytest.TempPathFactory) -> ValidatorRun:
    """Validate the fixture once in an isolated environment and parse its results.

    ``focus-validator==2.2.1`` declares ``numpy<2`` but leaves pyarrow unpinned,
    and current pyarrow requires NumPy 2. An override keeps the isolated tool
    environment installable without touching the project's dependencies.

    Returns:
        The failing rule IDs, the number of passing rules and the full output.

    Raises:
        pytest.skip.Exception: When ``uvx`` is missing or the FOCUS 1.4 rule
            set cannot be downloaded.
    """
    uvx = shutil.which("uvx")
    if uvx is None:
        pytest.skip("uvx is not on PATH, so the isolated focus-validator cannot run")

    overrides = tmp_path_factory.mktemp("focus-validator-env") / "overrides.txt"
    overrides.write_text("numpy>=2\n", encoding="utf-8")
    cmd = [
        uvx,
        "--from",
        VALIDATOR_SPEC,
        "--overrides",
        str(overrides),
        "python",
        str(VALIDATOR_SCRIPT),
        str(focus_path),
    ]
    completed = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=600,
    )
    output = completed.stdout + completed.stderr

    if RESULTS_HEADER not in completed.stdout:
        tail = _tail(output)
        download_failed = any(marker in output for marker in DOWNLOAD_FAILURE_MARKERS)
        if download_failed or completed.returncode != 0:
            pytest.skip(
                "focus-validator could not load the FOCUS 1.4 rule set "
                f"(network unavailable? rc={completed.returncode}). Output tail:\n{tail}"
            )
        pytest.fail(f"focus-validator produced no results section:\n{tail}")

    failing = frozenset(match.group(1) for match in FAILING_RULE.finditer(completed.stdout))
    passed = len(PASSING_RULE.findall(completed.stdout))
    return ValidatorRun(failing=failing, passed=passed, output=output)


def test_only_known_failures(validator_run: ValidatorRun) -> None:
    """No failing rule may fall outside the known validator quirks."""
    assert validator_run.passed > 0, (
        "focus-validator reported no passing rules, so an empty or failed run could "
        f"masquerade as success.\n\nValidator output (last {OUTPUT_TAIL_LINES} lines):\n"
        f"{_tail(validator_run.output)}"
    )
    unexpected = validator_run.failing - KNOWN_VALIDATOR_QUIRKS
    assert not unexpected, _failure_message(
        "focus-validator reported failures outside the known validator quirks:",
        unexpected,
        validator_run.output,
    )


def test_only_known_validator_quirks_remain(validator_run: ValidatorRun) -> None:
    """Phase 1 fixed every Phase 0 failure; only validator rule bugs remain."""
    unresolved = validator_run.failing - KNOWN_VALIDATOR_QUIRKS
    assert not unresolved, _failure_message(
        "FOCUS output still fails rules that are not known validator quirks:",
        unresolved,
        validator_run.output,
    )
