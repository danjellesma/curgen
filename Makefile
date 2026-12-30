.PHONY: install test test-serial test-parallel test-fast test-lowest package-check lint typecheck format clean all ci help import-pricing import-commitments-pricing docs docs-build compare-output run-example focus-check focus-validate

help:
	@echo "CURGen Development Commands"
	@echo ""
	@echo "  make install       - Install dependencies with uv"
	@echo "  make test         - Run full test suite (parallel, one worker per CPU)"
	@echo "  make test-serial  - Run full test suite in one process (for debugging)"
	@echo "  make test-fast    - Run tests excluding slow scale tests (parallel)"
	@echo "  make test-lowest  - Run the fast tests against the lowest allowed direct dependencies"
	@echo "  make package-check - Build and check the wheel and sdist, then run the installed wheel"
	@echo "  make lint         - Run ruff linter"
	@echo "  make typecheck    - Run mypy type checker"
	@echo "  make format       - Format code with ruff"
	@echo "  make clean        - Remove build artifacts and cache"
	@echo "  make all          - Run lint, typecheck, and test"
	@echo "  make ci           - What GitHub CI runs on a pull request, on this machine's OS and Python"
	@echo "  make compare-output - Check the output still matches origin/main (or BASE=ref) byte for byte"
	@echo "  make import-pricing SRC=dir - Validate a pricing artifact and import it into pricing/"
	@echo "  make import-commitments-pricing SRC=dir - Validate a commitments pricing handoff and import it"
	@echo "  make docs         - Serve the documentation site locally"
	@echo "  make docs-build   - Build the documentation site into site/ (strict)"
	@echo "  make focus-check  - Run the FOCUS conformance, reconciliation and golden-fixture tests"
	@echo "  make focus-validate - Run the opt-in external FOCUS validator (slow, downloads rules)"
	@echo ""

install:
	uv sync

# --dist worksteal lets idle workers take queued tests from busy ones, so a
# worker that drew a few long scenario runs does not hold up the whole suite.
# Every test writes to its own tmp_path, and determinism is checked inside each
# test (same seed, same bytes), so running in parallel does not weaken it.
PYTEST_PARALLEL = -n auto --dist worksteal

test:
	uv run pytest tests/ -v $(PYTEST_PARALLEL)

test-serial:
	uv run pytest tests/ -v

# Kept as an alias: `make test` is now parallel.
test-parallel: test

test-fast:
	uv run pytest tests/ -v -m "not slow" $(PYTEST_PARALLEL)

lint:
	uv run ruff check src/ tests/ scripts/
	uv run ruff format --check src/ tests/ scripts/

typecheck:
	uv run mypy src/curgen/ scripts/

format:
	uv run ruff format src/ tests/ scripts/

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache __pycache__
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true

all: lint typecheck test

# Documentation site. Strict mode is build-only: `zensical serve --strict` is unsupported.
docs:
	uv run --group docs zensical serve

docs-build:
	uv run --group docs zensical build --clean --strict

# The fast suite against the lowest version of each direct dependency that pyproject.toml
# allows, instead of uv.lock. It uses its own environment, .venv-lowest/. Resolving rewrites
# uv.lock, so the lockfile is copied aside first and put back afterwards.
test-lowest:
	cp uv.lock .uv.lock.test-lowest
	trap 'mv .uv.lock.test-lowest uv.lock' EXIT; \
	env -u UV_FROZEN -u UV_LOCKED UV_PROJECT_ENVIRONMENT=.venv-lowest \
	  uv run --resolution lowest-direct pytest tests/ -m "not slow" $(PYTEST_PARALLEL) -q

# Build the wheel and sdist and check their metadata, then install the wheel into a clean
# environment and run it outside the checkout, so it cannot fall back to the repository's own
# pricing, schema or scenario files. Everything goes in a temporary directory.
package-check:
	set -e; tmp="$$(mktemp -d)"; trap 'rm -rf "$$tmp"' EXIT; \
	uv build --out-dir "$$tmp/dist"; \
	uvx twine check --strict "$$tmp"/dist/*; \
	uv venv -q --python "$${UV_PYTHON:-3.14}" "$$tmp/smoke"; \
	uv pip install -q --python "$$tmp/smoke" "$$tmp"/dist/*.whl; \
	cd "$$tmp"; \
	smoke/bin/curgen --version; \
	smoke/bin/curgen run --preset solo --no-progress; \
	smoke/bin/curgen run --scenario scenarios/teaching/cost_change_detection.yaml --days 1 --no-progress

# What .github/workflows/ci.yml runs on a pull request, on this machine's operating system and
# Python. CI also runs `make test-lowest`, another Python and Windows after a merge, and on a
# pull request that changes the dependencies; run `make test-lowest` yourself for one of those.
ci: lint typecheck
	uv run pytest tests/ -m "not slow" $(PYTEST_PARALLEL) -q
	$(MAKE) package-check
	$(MAKE) docs-build

# Run many scenarios with this tree and with BASE, and compare every file they write. For a
# refactor or a speedup, where any difference is a bug.
BASE = origin/main

compare-output:
	uv run python scripts/compare_output.py --base "$(BASE)"

# Development shortcuts
run-example:
	uv run curgen run --scenario=scenarios/teaching/cost_change_detection.yaml --output=./output --dry-run

# Every FOCUS test that runs in `make test`/`ci`: column coverage and conformance,
# CUR 2.0 reconciliation (including commitment rows), partitions, and the golden
# FOCUS fixture. A fast gate for FOCUS work; CI already runs all of it.
FOCUS_TESTS = tests/test_golden_focus.py tests/test_commitments_focus.py tests/test_cli_focus.py \
	$(wildcard tests/test_focus_*.py)

focus-check:
	uv run pytest $(FOCUS_TESTS) -m "not slow" -n auto -q

# Opt-in: validates a full-lifecycle run and a commitment-heavy run with the
# upstream focus-validator, which downloads the FOCUS 1.4 rule set on first use.
# Excluded from `make test`/`ci`.
focus-validate:
	CURGEN_RUN_FOCUS_VALIDATOR=1 uv run pytest tests/test_focus_validator.py tests/test_commitments_focus.py -v

# Validate an externally produced pricing artifact and copy it into pricing/.
# SRC selects the handoff directory (or artifact file) for the target being run; each target
# defaults to the variable that names its own handoff.
import-pricing: SRC = $(CURGEN_PRICING_HANDOFF)
import-commitments-pricing: SRC = $(CURGEN_COMMITMENTS_HANDOFF)

import-pricing:
	@test -n "$(SRC)" || (echo "usage: make import-pricing SRC=<handoff dir> (or set CURGEN_PRICING_HANDOFF)" && exit 2)
	uv run python scripts/import_pricing.py "$(SRC)"

# The commitments handoff is aws_commitments.parquet + aws_commitments_provenance.json,
# with an optional private manifest.json. Its rates are stored as
# pricing/commitments/*.csv, and only the provenance is copied as it is.
import-commitments-pricing:
	@test -n "$(SRC)" || (echo "usage: make import-commitments-pricing SRC=<handoff dir> (or set CURGEN_COMMITMENTS_HANDOFF)" && exit 2)
	uv run python scripts/import_commitments_pricing.py "$(SRC)"
