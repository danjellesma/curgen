"""Opt-in conformance gate using the upstream ``focus-validator`` package.

The pinned validator bundles the FOCUS 1.2 rule set but downloads the 1.4 one from
GitHub, and a run takes tens of seconds, so this module stays out of
``make test`` and ``make ci`` unless ``CURGEN_RUN_FOCUS_VALIDATOR=1`` is set::

    CURGEN_RUN_FOCUS_VALIDATOR=1 uv run pytest tests/test_focus_validator.py -v

The validator is deliberately not a project dependency: ``focus-validator``
pins DuckDB and Polars below the versions CURGen uses, so it runs through an
isolated ``uvx`` environment instead. ``scripts/run_focus_validator.py`` is
the entry point inside that environment.

The only failures the gate tolerates are ``KNOWN_VALIDATOR_QUIRKS``: rules of each
version that are validator bugs, not output problems (see the constants below).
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
# rule set's inverted SkuPriceId conditions; the current fixture does not trip
# them, but another could. Every other rule must pass.
KNOWN_1_4_QUIRKS: frozenset[str] = frozenset(
    {
        "CAU-CostAndUsage-D-021-M",
        "CAU-CostAndUsage-D-038-M",
        "CAU-PricingCurrencyContractedUnitPrice-C-003-M",
        "CAU-PricingCurrencyContractedUnitPrice-C-012-C",
    }
)

# The 1.2 rule set omits the condition of the InvoiceId rule, and takes a charge for
# a third-party one whenever ProviderName and InvoiceIssuerName are spelled
# differently, which fails BilledCost-C-005-C and so its parent.
KNOWN_1_2_QUIRKS: frozenset[str] = frozenset(
    {"InvoiceId-C-004-C", "BilledCost-C-005-C", "BilledCost-C-000-M"}
)
KNOWN_VALIDATOR_QUIRKS = {"1.2": KNOWN_1_2_QUIRKS, "1.4": KNOWN_1_4_QUIRKS}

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


@pytest.fixture(scope="module", params=sorted(KNOWN_VALIDATOR_QUIRKS))
def version(request: pytest.FixtureRequest) -> str:
    """The FOCUS version to validate: those the pinned validator has rules for."""
    return str(request.param)


@pytest.fixture(scope="module")
def focus_path(version: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the golden scenario once and return its first FOCUS partition file."""
    output_dir = tmp_path_factory.mktemp("focus-validator")
    # The upstream validator has no 1.5 rule set, so the default version is not
    # validated here.
    run_dir = run_focus_scenario(FULL_LIFECYCLE_SCENARIO, output_dir, "--focus-version", version)
    files = focus_parquet_files(run_dir)
    # The full-lifecycle fixture is one calendar month, so there is exactly one
    # partition; validating it validates the whole FOCUS output.
    assert len(files) == 1, files
    return files[0]


@pytest.fixture(scope="module")
def validator_run(
    version: str, focus_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> ValidatorRun:
    """Validate the fixture once in an isolated environment and parse its results.

    ``focus-validator==2.2.1`` declares ``numpy<2`` but leaves pyarrow unpinned,
    and current pyarrow requires NumPy 2. An override keeps the isolated tool
    environment installable without touching the project's dependencies.

    Returns:
        The failing rule IDs, the number of passing rules and the full output.

    Raises:
        pytest.skip.Exception: When ``uvx`` is missing or the rule set
            cannot be downloaded.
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
        "--validate-version",
        version,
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
        if any(marker in output for marker in DOWNLOAD_FAILURE_MARKERS):
            pytest.skip(
                f"focus-validator could not load the FOCUS {version} rule set "
                f"(network unavailable? rc={completed.returncode}). Output tail:\n{tail}"
            )
        pytest.fail(f"focus-validator produced no results (rc={completed.returncode}):\n{tail}")

    failing = frozenset(match.group(1) for match in FAILING_RULE.finditer(completed.stdout))
    passed = len(PASSING_RULE.findall(completed.stdout))
    return ValidatorRun(failing=failing, passed=passed, output=output)


def test_only_known_failures(version: str, validator_run: ValidatorRun) -> None:
    """No failing rule may fall outside the known validator quirks."""
    assert validator_run.passed > 0, (
        "focus-validator reported no passing rules, so an empty or failed run could "
        f"masquerade as success.\n\nValidator output (last {OUTPUT_TAIL_LINES} lines):\n"
        f"{_tail(validator_run.output)}"
    )
    unexpected = validator_run.failing - KNOWN_VALIDATOR_QUIRKS[version]
    assert not unexpected, _failure_message(
        "focus-validator reported failures outside the known validator quirks:",
        unexpected,
        validator_run.output,
    )
