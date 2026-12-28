"""Run the upstream ``focus-validator`` against a FOCUS Parquet file.

The validator is not a project dependency: ``focus-validator==2.2.1`` pins
DuckDB and Polars below the versions CURGen uses, so it must run in its own
isolated environment (see ``make focus-validate`` and
``tests/test_focus_validator.py``). This script is the seam between that
environment and ours: run it with::

    uvx --from focus-validator==2.2.1 python scripts/run_focus_validator.py <focus.parquet>

It exists because the validator opens its ``focus_validator/rules/
currency_codes.csv`` resource relative to the process working directory, so the
command has to ``chdir`` into the installed package before validating. It takes
one positional argument (the Parquet file) and prints the validator's console
report to stdout. An optional ``--applicability-criteria <VALUE>`` argument is
passed through to the validator's own CLI, so callers can ask it to report
warning-level criteria (for example ``--applicability-criteria ALL``); without
the flag no such argument is sent. ``--validate-version <VALUE>`` selects the
rule set and defaults to 1.4.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import focus_validator  # type: ignore[import-not-found]
import focus_validator.main  # type: ignore[import-not-found]

#: Argument list the validator's own CLI expects, without the program name.
#: ``--applicability-criteria`` is deliberately absent: it is only appended when
#: the caller asks for it, so the default invocation stays unchanged.
VALIDATOR_ARGS = (
    "--data-format",
    "parquet",
    "--focus-dataset",
    "CostAndUsage",
    "--output-type",
    "console",
    "--show-violations",
)

APPLICABILITY_CRITERIA_FLAG = "--applicability-criteria"

VALIDATE_VERSION_FLAG = "--validate-version"
DEFAULT_VALIDATE_VERSION = "1.4"

USAGE = (
    "usage: run_focus_validator.py <focus.parquet> [--validate-version <VALUE>] "
    "[--applicability-criteria <VALUE>]"
)


def main(argv: list[str] | None = None) -> int:
    """Validate one FOCUS Parquet file and return the validator's exit status.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv``. Exactly one
            positional argument is expected, the FOCUS Parquet file to
            validate, optionally preceded or followed by
            ``--validate-version <VALUE>`` and
            ``--applicability-criteria <VALUE>``.

    Returns:
        ``0`` when the validator completes, ``2`` for bad usage. Validator
        exceptions propagate, so a failed download or invalid run is visible
        in the subprocess return code.
    """
    args = sys.argv[1:] if argv is None else argv
    options = {VALIDATE_VERSION_FLAG: DEFAULT_VALIDATE_VERSION}
    positional: list[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in (APPLICABILITY_CRITERIA_FLAG, VALIDATE_VERSION_FLAG):
            if index + 1 >= len(args):
                print(USAGE, file=sys.stderr)
                return 2
            options[argument] = args[index + 1]
            index += 2
            continue
        positional.append(argument)
        index += 1
    if len(positional) != 1:
        print(USAGE, file=sys.stderr)
        return 2

    data_file = Path(positional[0]).resolve()
    validator_args = list(VALIDATOR_ARGS)
    for flag, value in options.items():
        validator_args += [flag, value]
    # ``currency_codes.csv`` is opened relative to the package's grandparent
    # directory, so the validator must see that directory as its CWD.
    os.chdir(Path(focus_validator.__file__).resolve().parent.parent)
    sys.argv = [
        "focus-validator",
        "--data-file",
        str(data_file),
        *validator_args,
    ]
    result = focus_validator.main.main()
    return 0 if result is None else int(result)


if __name__ == "__main__":
    sys.exit(main())
