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
report to stdout.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import focus_validator  # type: ignore[import-not-found]
import focus_validator.main  # type: ignore[import-not-found]

#: Argument list the validator's own CLI expects, without the program name.
VALIDATOR_ARGS = (
    "--validate-version",
    "1.4",
    "--data-format",
    "parquet",
    "--focus-dataset",
    "CostAndUsage",
    "--output-type",
    "console",
    "--show-violations",
)


def main(argv: list[str] | None = None) -> int:
    """Validate one FOCUS Parquet file and return the validator's exit status.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv``. Exactly one
            argument is expected: the FOCUS Parquet file to validate.

    Returns:
        ``0`` when the validator completes, ``2`` for bad usage. Validator
        exceptions propagate, so a failed download or invalid run is visible
        in the subprocess return code.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(
            "usage: run_focus_validator.py <focus.parquet>",
            file=sys.stderr,
        )
        return 2

    data_file = Path(args[0]).resolve()
    # ``currency_codes.csv`` is opened relative to the package's grandparent
    # directory, so the validator must see that directory as its CWD.
    os.chdir(Path(focus_validator.__file__).resolve().parent.parent)
    sys.argv = [
        "focus-validator",
        "--data-file",
        str(data_file),
        *VALIDATOR_ARGS,
    ]
    result = focus_validator.main.main()
    return 0 if result is None else int(result)


if __name__ == "__main__":
    sys.exit(main())
