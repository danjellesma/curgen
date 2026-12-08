.PHONY: install test test-parallel test-fast lint typecheck format clean all ci help import-pricing import-commitments-pricing docs docs-build run-example focus-validate

help:
	@echo "CURGen Development Commands"
	@echo ""
	@echo "  make install       - Install dependencies with uv"
	@echo "  make test         - Run full test suite (serial, deterministic)"
	@echo "  make test-parallel - Run full test suite in parallel"
	@echo "  make test-fast    - Run tests excluding slow scale tests (parallel)"
	@echo "  make lint         - Run ruff linter"
	@echo "  make typecheck    - Run mypy type checker"
	@echo "  make format       - Format code with ruff"
	@echo "  make clean        - Remove build artifacts and cache"
	@echo "  make all          - Run lint, typecheck, and test"
	@echo "  make ci           - What CI runs on every pull request (lint, typecheck, both hash seeds)"
	@echo "  make import-pricing SRC=dir - Validate a pricing artifact and import it into pricing/"
	@echo "  make import-commitments-pricing SRC=dir - Validate a commitments pricing handoff and import it"
	@echo "  make docs         - Serve the documentation site locally"
	@echo "  make docs-build   - Build the documentation site into site/ (strict)"
	@echo "  make focus-validate - Run the opt-in external FOCUS 1.4 validator (slow, downloads rules)"
	@echo ""

install:
	uv sync

test:
	uv run pytest tests/ -v

test-parallel:
	uv run pytest tests/ -v -n auto

test-fast:
	uv run pytest tests/ -v -m "not slow" -n auto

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

# Local equivalent of the lint, typecheck and test jobs in .github/workflows/ci.yml,
# including the random-hash-seed pass.
ci: lint typecheck
	PYTHONHASHSEED=0 uv run pytest tests/ -m "not slow" -n auto -q
	PYTHONHASHSEED=random uv run pytest tests/ -m "not slow" -n auto -q

# Development shortcuts
run-example:
	uv run curgen run --scenario=scenarios/teaching/cost_change_detection.yaml --output=./output --dry-run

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
# with an optional private manifest.json. Only the first two are copied into pricing/.
import-commitments-pricing:
	@test -n "$(SRC)" || (echo "usage: make import-commitments-pricing SRC=<handoff dir> (or set CURGEN_COMMITMENTS_HANDOFF)" && exit 2)
	uv run python scripts/import_commitments_pricing.py "$(SRC)"
