# Contributing to CURGen

CURGen is a single-maintainer project. Contributions are welcome, particularly bug reports,
real-world scenario YAMLs, and service coverage — see [What would help
most](#what-would-help-most).

## Building and installing

```bash
uv build                      # dist/*.whl and dist/*.tar.gz
uv pip install dist/curgen-*.whl
```

The wheel bundles its data (pricing snapshot, pinned schemas, example scenarios) under
`curgen/_data/`, so an installed `curgen` runs without a checkout. `curgen.data` resolves the
packaged copy first and falls back to the repository root, which is why the same code works in
both layouts. `tests/test_packaging.py` guards that configuration — if you add a data file,
add it to the `force-include` table in `pyproject.toml` too.

To find a shipped example scenario from Python:

```python
from curgen.data import example_scenario

path = example_scenario("teaching", "cost_change_detection.yaml")
```

## Setup

Requires **Python 3.12+** and [uv](https://docs.astral.sh/uv/).

```bash
uv sync          # or: make install
uv run curgen run --scenario=scenarios/teaching/cost_change_detection.yaml --dry-run
```

Everything runs through uv. There is no virtualenv to activate and no global install.

### Secret scanning before you commit

```bash
uvx pre-commit install    # installs the git hook from .pre-commit-config.yaml
```

The hook runs [gitleaks](https://github.com/gitleaks/gitleaks) on your staged changes, using the
allowlists in `.gitleaks.toml`, and stops the commit on a hit. `uvx pre-commit run gitleaks`
re-runs it without committing. GitHub secret scanning with push protection is enabled on the
repository too, so a real credential is also blocked at push time.

The project simulates AWS bills, so its tests and pricing tables contain fake secret ARNs, secret
IDs and `_per_month` price keys that trip the generic API-key rule. The allowlist is scoped to
that rule and to those shapes; never widen it to silence a finding instead of inspecting it. The
hook builds gitleaks from source on first use; pre-commit downloads a Go toolchain for it if you
don't have one, so the first run needs network access.

## Before you open a pull request

```bash
make all         # lint + typecheck + test
make ci          # mirrors the pull-request checks
```

GitHub Actions on github.com/danjellesma/curgen is the merge gate: a pull request merges only
once the `CI OK` check passes. The workflows are in `.github/workflows/`; `ci.yml` explains in its
header what runs and when. In short, every pull request that touches more than docs runs lint and
typecheck, the fast suite once on the oldest supported Python, and an install-and-run check of the
built wheel. A docs-only change runs the strict docs build. Newer Pythons, the oldest allowed
dependency versions and Windows are checked after each merge to main, and on a pull request that
changes `pyproject.toml`, `uv.lock` or `ci.yml`. A failure there does not block other pull
requests, but fix it before the next release. The scale tests run weekly.

`make ci` runs the same checks on your machine's Python and operating system. Run it before you
push.

Or individually:

| Command | What it does |
|---|---|
| `make help` | List every target |
| `make lint` | `ruff check` + `ruff format --check` over `src/`, `tests/`, `scripts/` |
| `make format` | `ruff format` — run this rather than editing formatting by hand |
| `make typecheck` | `mypy` in strict mode over `src/curgen/` **and `scripts/`** |
| `make test` | Full suite, in parallel across all CPUs (pytest-xdist) |
| `make test-fast` | Skips `slow`-marked scale tests — use this while iterating |
| `make test-serial` | Full suite in one process — for debugging a failure, not for the gate |
| `make ci` | Lint, typecheck, the fast suite, the wheel check and the docs build, as CI does on a pull request |
| `make compare-output` | Compare every output file with `origin/main`'s, for a change that should not alter output |
| `make clean` | Remove caches |

Scale tests are marked `slow`. `make test` runs everything in parallel and takes a couple of
minutes on an 8-core machine; `make test-fast` is under a minute. Running in parallel does not
weaken the determinism checks: each one runs its scenarios twice inside a single test and
compares bytes, and every test writes only to its own `tmp_path`.

A module-scoped fixture is built again on every worker that runs one of its tests. If it runs
several scenarios, run each one when a test first asks for it, as `tests/test_focus_conformance.py`
does, instead of all of them up front.

---

## Architecture

CURGen is a **Director-Observer** discrete-event simulation.

```
                    ┌──────────────────────────┐
                    │      FluxDirector        │
                    │  SimPy clock + world     │
                    │  state + billing ledger  │
                    └────────────┬─────────────┘
                                 │ notifies
                    ┌────────────▼─────────────┐
                    │        Observers         │
                    │  on_state_change         │
                    │  on_hour_boundary        │
                    │  on_tag_change           │
                    │  finalize                │
                    └────────────┬─────────────┘
                                 │ renders at finalize
              ┌──────────────────┴──────────────────┐
              ▼                                     ▼
      ground_truth/*.jsonl                 cur2/data/BILLING_PERIOD=*/
      (the answer key)                    (the CUR 2.0 bill)
```

### `director/` is a package

`FluxDirector` (`src/curgen/director/`, imported as `from curgen.director import FluxDirector`)
owns the SimPy clock and the world state. It is assembled from:

- `director/core.py` — `DirectorCoreMixin` (shared SimPy wiring, ID/ARN helpers, and the
  billing-change and notification chokepoints every mutation routes through) plus the assembled
  `FluxDirector` class itself (dispatcher, baseline init, run loop).
- `director/services/<service>.py` — one mixin per service with its `create_*` / `delete_*` /
  `modify_*` methods and `_transition_*` callbacks.

**To find how a service works, read that service's file** rather than `core.py`. It was a single
8.4K-line `director.py` until 2026-09-21.

### Observers

Observers are read-only subscribers with four callbacks: `on_state_change`, `on_hour_boundary`,
`on_tag_change`, `finalize` (`observers/base.py`).

| Observer | File | Writes |
|---|---|---|
| `CUR2Observer` | `observers/cur2.py` | `cur2/data/BILLING_PERIOD=YYYY-MM/` (one file per month) |
| `GroundTruthObserver` | `observers/ground_truth.py` | `ground_truth/*.jsonl`, `anomalies.json` |
| `FocusObserver` | `observers/focus.py` | `focus/data/BILLING_PERIOD=YYYY-MM/` and `focus/metadata/BILLING_PERIOD=YYYY-MM/` (one data file and manifest per month, per requested spec version) — experimental and opt-in: written only when `--focus` (or `--focus-version`) or `output.focus_enabled` is set, so a default `curgen run` produces no `focus/` directory. |

### World state

`WorldState` (`world.py`) is a plain dict of resources, iterated in insertion order. **State
changes go through `world.update_resource_state(...)`**, which also records EC2 state
transitions; assigning `resource.state` directly skips that. `tests/test_service_lifecycles.py`
drives every service's real create, transition and delete path through the director.

### Rendering is ledger-driven, not event-driven

`CUR2Observer.on_state_change` and friends are **no-ops**. Every priced mutation instead goes
through `_record_billing_change`, which opens or closes an entry in the `IntervalLedger`
(`billing_interval.py`). At `finalize()`, the director closes all open intervals and the
observer expands the whole closed-interval ledger into hourly rows in one pass.

This is the central optimization: polling every resource every hour is O(resources × hours),
whereas intervals are O(changes). `_record_billing_change` is the single chokepoint — if you
add a priced attribute, route it through there.

### Adding a FOCUS spec version

1. **`schemas/focus_v1_<x>_columns.json`** — every column in the published spec order, each with
   `column_name`, `type`, `nullable`, `in_scope`, `group` and `description`. Copy the previous
   version's file and diff it against the new spec rather than hand-typing it. A version that only
   adds columns is a small diff; say so if the difference was established by hand because the spec
   has no changelog.
2. **Register it** in `curgen/data.py` (`FOCUS_V1_<x>_COLUMNS_JSON`, plus `missing_data()`) and
   `curgen/schemas.py` (`FOCUS_COLUMNS_JSON`, which derives `SUPPORTED_FOCUS_VERSIONS`; bump
   `LATEST_FOCUS_VERSION` only if the new version is the intended default).
3. **`pyproject.toml`** — add the JSON to the wheel force-include, or the installed package cannot
   read it.
4. **`scripts/gen_docs.py`** — add it to `SCHEMA_PATHS`, then run
   `uv run python scripts/gen_docs.py`.
5. **Tests** — extend schema conformance (every version, and the delta between adjacent versions),
   the observer (each file matches its pinned schema, with identical rows and costs across
   versions), the CLI (`--focus-version` and the `curgen query` views) and packaging.
6. **Docs that carry counts** — README, `docs/OUTPUT_FORMAT_SPEC.md` §1b and its version-history
   row, `docs/guides/output-options.md`, `docs/GLOSSARY.md`, `docs/limitations.md`, CHANGELOG.

FOCUS 1.2 is the exception to "published spec order": it is pinned from AWS's own `FOCUS_1_2_AWS`
table, and `curgen/focus_aws.py` converts rendered rows to it.

Pinned files are the source of truth (decision D-B), so the JSON diff is the review artefact. If
the new version becomes the default, say so in the CHANGELOG and note that default filenames
change.

### Known-false behaviour

Do not "fix" these by assuming they work, and do not build on them:

- **`manifest.json` does not carry per-event expected costs, by design.** It lists each scripted
  event's `hour` and `action` plus an `expected_delta_source` pointer. The authoritative deltas
  are timestamped per resource in `ground_truth/*.jsonl`. See the README's Known Limitations for
  why a per-event figure is not exactly computable.
- **A silently degraded run still exits 0** unless you pass `--strict`. A degraded run is one
  with a zero-match or silent scripted event (`diagnostics.event_warnings`), a refused action, an
  ignored declared field (`diagnostics.ignored_fields`), or a pricing fallback.

---

## Determinism

This is a hard requirement, enforced by the golden and determinism test suites. Treat any change
that threatens it as a bug, not a trade-off.

- `world.random = Random(scenario.seed)`. The stochastic planner gets its **own**
  `Random(seed + 1)`, so adding stochastic configuration does not shift scripted-event randomness.
- Commitment identifiers draw from their **own** seeded RNG,
  `world.commitment_random = Random(f"{seed}:commitments")`, never `world.random`, so purchasing
  or removing a commitment never shifts the resource stream (resource IDs and their seed-derived
  Availability Zones).
- The hour-tick SimPy process **must be registered before the stochastic process** in
  `director.run()`. Reordering them changes event interleaving and breaks reproducibility.
- New randomness must draw from those generators — never `random.*` at module level, never
  `datetime.now()`.
- **Observers must not draw from `world.random`.** Doing so shifts every later draw in the
  simulation, resource IDs included, so attaching or removing an observer changes CUR output.
  The removed CloudTrail and Inventory observers did exactly this. If an observer needs
  randomness, give it its own seeded `Random`.
- **Never iterate a `set`/`frozenset` of resource IDs to build output or to pair elements
  positionally.** Set iteration order for strings is derived from their hashes, so it changes
  with `PYTHONHASHSEED` even at a fixed scenario seed. Sort by resource ID instead.
  `tests/test_hash_seed_independence.py` checks that a full run's output is byte-identical
  across hash seeds.

One caveat before you regenerate the golden fixture: **byte-identical output holds within an
environment, not across pyarrow versions.** pyarrow writes its own version into the Parquet
footer (`created_by`), so identical row content can still produce a differing file. If a
regeneration shows a diff that `duckdb` reports as zero differing rows in both directions, it
is the writer version stamp rather than a real change.

## Invariants

- **Baseline resources are silent.** `_initialize_baseline()` runs under `_suppress_notifications`,
  so baseline resources bill in CUR but produce no ground-truth creation record. Intentional —
  they predate the simulation window. Don't "fix" it.
- **Temporal consistency:** CUR usage hours and ground-truth timestamps align.
- **Offline:** pricing comes only from `pricing/aws_pricing.json`. Refreshing it is a manual,
  out-of-band step that is never run in tests (see [Pricing data](#pricing-data)).

---

## Adding a new AWS service

A service touches these places, in order:

1. **`models.py`** — a `<Svc>Resource` pydantic model plus its state enum.
2. **`pricing.py`** — `price_<svc>()` on `PricingLoader` returning decomposed `LineItem`s
   (not a single blended float), plus its keys in `pricing/aws_pricing.schema.json`.
   `tests/test_pricing_schema.py` fails if the loader reads a key the schema does not declare, or
   the schema declares one nothing reads. The prices themselves come from the exporter: once the
   schema has the keys, open an issue asking for them, and they arrive in the next
   [delivery](#pricing-data). Don't add them to `pricing/aws_pricing.json` by hand; the lock file
   check fails if you do.
3. **`director/services/<svc>.py`** — `create_*` / `delete_*` / `modify_*` methods plus
   `_transition_*` SimPy callbacks on a new `<Svc>DirectorMixin(DirectorCoreMixin)`; mirror an
   existing service. After `world.add_resource(resource)`, pass `resource.id` to every timer and
   return it, not the ARN you built: a reused name gets an internal ID (`curgen/lifetimes.py`).
   Output uses `resource.aws_id`. Then add the mixin to `FluxDirector`'s base classes and add a dispatch
   branch in `_execute_scripted_event`.
4. **`scenario.py`** — add the action names to `VALID_ACTIONS`, and any new per-service fields.
   `ScriptedEvent` is `extra="allow"`, so an unknown field still loads, but it is recorded as an
   ignored field rather than silently dropped; `VALID_ACTIONS` membership is the real gate. Add
   the action's fields to `ACTION_FIELDS` and, if the service has one,
   `BASELINE_SERVICE_FIELDS` / `WASTE_TYPE_FIELDS` in `src/curgen/input_fields.py` — the
   `tests/test_ignored_fields.py` AST drift test fails if the tables and dispatcher disagree.
   Add the service to `BaselineResource`'s validator only if it can be a baseline resource.
5. **`selector.py`** — import the resource class and add its selector keys to
   `VALID_SELECTOR_KEYS`.
6. **Observers** — CUR line items (`observers/cur2.py`, and `observers/focus.py`) and
   ground-truth cost rows.
7. **Tests** — line-item prices and service-specific rules in `tests/test_<svc>.py`, a row in the
   tables of `tests/test_service_billing.py`, `tests/test_service_lifecycles.py` and
   `tests/test_service_guards.py`, plus an entry in a scenario YAML.

Then run `uv run python scripts/gen_docs.py`. The action and selector references are generated
from `VALID_ACTIONS` and `VALID_SELECTOR_KEYS`, so they update themselves; `make test` fails if
you forget.

`tests/test_scenario_action_coverage.py` asserts that `VALID_ACTIONS` and the dispatcher agree
in both directions, so a new action must appear in both or the suite fails.

---

## Pricing data

`pricing/aws_pricing.json` is produced outside this repository, from the public AWS Price List
offer files, in the layout `pricing/aws_pricing.schema.json` defines
([docs/reference/pricing-schema.md](docs/reference/pricing-schema.md)). CURGen owns the schema;
the exporter builds against it and hands over the artifact plus a `manifest.json`.

To take a new snapshot:

```bash
make import-pricing SRC=/path/to/handoff        # or set CURGEN_PRICING_HANDOFF
uv run python scripts/gen_docs.py
```

`scripts/import_pricing.py` refuses the artifact, leaving `pricing/` untouched, if:
- it has no manifest, or the manifest doesn't name a committed exporter version and a data
  snapshot;
- its sha256 doesn't match the manifest;
- it fails the schema (types, key names, price bounds);
- a region block is missing a required key that `provenance.omitted` doesn't list;
- its provenance doesn't account for every service;
- it contains local paths, internal file names, or a pattern from `.private-denylist`;
- it drops a service or region the current file has;
- it drops any single price that `provenance.omitted` doesn't list, or moves one by more than 10%;
- an exported service still falls back to a default price in the bundled scenarios.

Real AWS changes trip the price check too: AWS retires instance types and cuts prices. Look each
one up, then accept it with the pattern the error prints, for example
`uv run python scripts/import_pricing.py SRC --allow-removed 'ec2.*.m1.small.hourly_price'`
(`--allow-price-change` for a move). `make import-commitments-pricing` applies the same rules to
the commitments pair.

A successful import writes `pricing/pricing.lock.json`: file hashes, exporter commit, data
snapshot, AWS offer dates and the changes you accepted. `tests/test_pricing_audit.py` fails if a
pricing file no longer matches it.

It prints the per-service fallback counts before and after. New prices move golden output, so
regenerate the fixtures in their own commit and say so in the pull request. An exporter can run
the same checks without importing: `uv run python scripts/import_pricing.py SRC --check-only`.

`scripts/update_pricing.py` (boto3, 5 services) predates this flow and is kept for one-off spot
checks; don't use it to replace the bundled file.

## Testing

- **`tests/test_golden.py`** compares output against the committed dataset in
  `tests/golden/expected/`. Any intentional output change requires regenerating it — and the
  authoritative procedure is the module docstring of that file. **Do not regenerate with
  `curgen run`**: the CLI nests output under `<scenario>_<timestamp>/`, which produces a
  fixture tree that looks right and is broken. Regeneration also rewrites
  `cur2/cur2_summary.json`, a text sidecar of per-service/per-date row counts, cost and
  distinct resource IDs; the Parquet diff is binary and unreadable, so the sidecar diff *is*
  the review, and the commit message should quote it. Construct `FluxDirector` directly in Python.
- **`tests/test_golden_focus.py`** does the same for FOCUS against `tests/golden/focus/`, a run
  of `scenarios/teaching/reserved_instances.yaml` that covers every charge shape. Regenerate it
  with `uv run pytest tests/test_golden_focus.py --regen-golden-focus`, and quote the
  `focus_summary.json` diff in the commit message. `make focus-check` runs it together with the
  FOCUS conformance and reconciliation suites.
- **`make compare-output`** checks that a change leaves output alone, which the golden tests
  cannot do for most services: they cover two scenarios. It runs every teaching and template
  scenario, plus one that uses the remaining actions, with your tree and with `origin/main`
  (`BASE=<ref>` for another commit), at hourly, daily and split-cost settings. It then compares
  every file byte for byte. Run it for any refactor or speedup. For an intended output change it
  shows which scenarios and columns the change reaches. `scripts/compare_output.py --help` lists
  the options. A new action must appear in one of those scenarios;
  `tests/test_compare_output.py` fails otherwise.
- **`tests/test_scenario_determinism.py`** re-runs scenarios and diffs the output.
- **`tests/test_generated_docs.py`** fails if anything under `docs/reference/` is stale.
- **`tests/test_service_lifecycles.py`** drives every service's lifecycle through the director.
- **`tests/test_cid_dashboards.py`** runs AWS's own Cloud Intelligence Dashboards queries on
  CURGen output. If a change leaves a column blank, fix the value or add a true reason to
  `ALLOWED_BLANK`. `tests/fixtures/cid/README.md` explains how to refresh AWS's queries.

---

## Documentation

Two rules, both learned the hard way:

1. **No `file:line` references in documentation.** Cite symbols and files
   (`PricingLoader.fallbacks`, `director/core.py:_execute_scripted_event`), never line numbers.
   Nine line-number citations had already gone stale; the `director.py` → `director/` split
   invalidated every one of them at once. Line numbers belong in code comments.

2. **Never hand-copy a machine-readable fact into prose.** CLI flags, the action list, the
   selector keys, the price tables and the schema columns are all generated by
   `scripts/gen_docs.py` into `docs/reference/`. The hand-written copies that preceded them had
   already drifted — the README listed 71 of 73 actions, 60 of 72 selector keys and 9 of 12
   flags. If a number can be read from code, generate it.

So: hand-written docs *link* to `docs/reference/` and explain intent, ordering and gotchas.
They do not restate contents. Regenerate with `uv run python scripts/gen_docs.py`; the guard
test fails on drift and, deliberately, on hand-edits too.

---

## Releasing

Maintainers only. Releases are published by `.github/workflows/release.yml` through PyPI
trusted publishing, so no token is stored anywhere.

1. Set the version in `pyproject.toml` and `src/curgen/__init__.py`, run `uv lock`, and update
   the version in `tests/golden/expected/manifest.json`. Use a pre-release version
   (`0.5.0rc1`) for a release candidate.
2. Optionally, run the Release workflow by hand to publish `main` to TestPyPI first.
3. Tag the commit `v<version>` and push the tag. The workflow checks the tag matches the
   version, publishes to PyPI and creates the GitHub release, marked as a pre-release for
   `a`, `b` and `rc` versions. If the tag push does not start the workflow, run it by hand and
   pick the tag instead of a branch: that does the same release.

---

## What would help most

In rough priority order, since this is a one-person project:

1. **Bug reports against real CUR data** — especially pricing or schema mismatches.
2. **Service coverage.** All 22 services have create/delete and some lifecycle, but depth varies
   a lot. The [actions reference](docs/reference/actions.md) shows where.
3. **Realistic scenario YAMLs.** Different topologies, regions and account structures are more
   valuable than more features.
4. **Pricing coverage for omitted keys.** All 22 services cover the 36 standard regions, but a
   few individual keys have no AWS source (listed in `provenance.omitted`). Closing one needs a
   published price and an exporter row, not engineering effort; until then the fallback is
   recorded rather than silently guessed.
5. **Fixes to the known-false behaviour above.**