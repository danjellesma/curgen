# Contributing

`CONTRIBUTING.md` at the repository root is the full guide: architecture, determinism rules,
invariants, and how to add a service. This page is the short version.

## Setup

CURGen uses Python 3.14+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
make test-fast    # skip the slow scale tests
make all          # lint, typecheck and test
make ci           # mirrors the pull-request checks; do this before you push
```

GitHub Actions is the merge gate: a pull request merges only once the `CI OK` check passes, and
Actions minutes are free for this public repository. The workflows live in `.github/workflows/`.

Install the secret-scanning hook before your first commit (`uvx pre-commit install`); it runs
gitleaks on staged changes and stops the commit on a hit. GitHub secret scanning with push
protection is enabled as well. `CONTRIBUTING.md` at the repository root covers the hook.

## What helps most

Bug reports against real CUR data are the most useful thing you can send, especially pricing or
schema mismatches. After that come deeper service coverage and realistic scenario YAMLs.

## Docs

The site is built with [Zensical](https://zensical.org/).

```bash
make docs         # serve locally
make docs-build   # strict build into site/
```

- Add new pages to `nav` in `zensical.toml`. A page left out of `nav` still gets built, so anything
  internal must go in `exclude_docs`.
- Files under `docs/reference/` are generated. Don't edit them. Run
  `uv run python scripts/gen_docs.py` instead. `make test` fails if they drift.
- Link to the reference pages rather than copying flags, prices, actions or column names by hand.

## Golden dataset

`tests/golden/expected/` holds a committed run that tests compare against. Don't regenerate it with
`curgen run`, because that nests output under a timestamped directory and produces a broken
fixture. The procedure is in the module docstring of `tests/test_golden.py`.
