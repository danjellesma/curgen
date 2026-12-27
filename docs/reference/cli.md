<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# CLI Reference

```
curgen presets [--json]                            # list the bundled presets
curgen run    --preset <name> [options]            # simulate a bundled preset
curgen run    --scenario <file> [options]          # simulate your own scenario
curgen score  <run_dir> <findings_file> [options]  # score detector findings against the answer key
curgen new    [<template> [<path>]]                # list templates, or copy one to edit
curgen query  <run_dir> "<sql>"                    # query a finished run with DuckDB
```

Generated from the argparse parsers in `src/curgen/cli.py`, so this table cannot disagree with `curgen run --help` — which remains authoritative if the two ever appear to conflict.

## `curgen run`

| Flag | Default | Description |
|---|---|---|
| `-h`, `--help` | — | show this help message and exit |
| `--scenario` | unset | Path to scenario YAML file (give this or --preset) |
| `--preset` | unset | Run a bundled preset by name (see 'curgen presets'); give this or --scenario |
| `--days` | unset | Override the simulated duration, in days (1-365) |
| `--start` | unset | Override the simulation start date |
| `--output` | `./output` | Output directory (default: ./output) |
| `--jobs`, `-j` | unset | Worker threads for rendering CUR 2.0 and FOCUS files. Output is identical for every value. Default: $CURGEN_JOBS if set, else the available CPUs, at most 4 |
| `--fidelity` | unset, one of `full`, `aggregated` | CUR granularity: 'full' is hourly throughout; 'aggregated' rolls usage before the last output.cur.hourly_window_days days up to daily rows. Default: the scenario's output.cur.aggregation_enabled, which is off unless set |
| `--dry-run` | off | Show configuration without running simulation |
| `--seed` | unset | Override the random seed from the scenario file |
| `--cadence` | unset, one of `none`, `business` | Override demand.cadence.profile: 'business' (the default) uses the smooth, time-zone-aware business-hours curve and enables demand; 'none' switches to the three-block UTC curve. Default: the scenario's demand.cadence.profile, which is business unless set |
| `--progress`, `--no-progress` | unset | Progress display. Default: a live in-place bar when stdout is a terminal, a few plain milestone lines otherwise. --progress forces plain lines even when piped; --no-progress turns progress off |
| `--strict` | off | Exit 3 if the run silently degraded: a scripted event matched no resources or had no effect, an action refused a resource it selected, a field was ignored, or a price fell back to a default |
| `--no-ground-truth` | unset | Skip ground-truth JSONL generation and emit CUR only. Saves the per-hour full re-pricing of every resource (~27% of runtime) |
| `--ground-truth` | off | Force ground-truth output on, overriding output.ground_truth_enabled: false |
| `--focus`, `--no-focus` | unset | Also emit FOCUS Parquet under focus/ (--no-focus to force it off). Versions come from output.focus_versions / --focus-version, default 1.5. Default: the scenario's output.focus_enabled, which is off unless set |
| `--focus-version` | unset, one of `1.2`, `1.4`, `1.5` | FOCUS spec version to write; repeat for more than one (e.g. --focus-version 1.4 --focus-version 1.5). Implies --focus unless --no-focus is given. Default: the scenario's output.focus_versions, which is 1.5 (latest) unless set |
| `--focus-granularity` | unset, one of `hourly`, `daily` | FOCUS row granularity. daily rolls every one-hour charge period up to its UTC day; one-off and longer rows are unchanged. Implies --focus unless --no-focus is given. Default: the scenario's output.focus_granularity, which is hourly unless set |
| `--cur-granularity` | unset, one of `hourly`, `daily` | CUR 2.0 row granularity. daily rolls every one-hour row up to its UTC day in every period, including commitment-covered and split cost allocation rows, and takes precedence over --fidelity aggregated and output.cur.hourly_window_days. One-off and longer rows are unchanged. Default: the scenario's output.cur.granularity, which is hourly unless set |
| `--split-cost-allocation`, `--no-split-cost-allocation` | unset | Render CUR 2.0 split cost allocation rows for EKS node groups and EC2 instances tagged ecs-cluster: one zero-cost AmazonEKS/AmazonECS row per synthesized pod or task per vCPU and GB hour, with the split_line_item_* columns filled. FOCUS output splits each host charge into one row per pod or task, plus one for unused capacity. Totals are unchanged. --no-split-cost-allocation forces it off. Default: the scenario's output.split_cost_allocation, which is off unless set |
| `--restated-bill`, `--no-restated-bill` | unset | Write dated restatement executions of each billing period in the AWS 'create new' layout (--no-restated-bill forces it off). The other settings live in output.cur.restated_bill. Default: the scenario's output.cur.restated_bill.enabled, which is off unless set |
| `-v`, `--verbose` | `0` | More log output on stderr (-v info, -vv debug) |
| `-q`, `--quiet` | off | Only log errors on stderr |

## `curgen presets`

Lists the bundled presets (size presets first) with the team each looks like, approximate monthly spend and resource count. Run one with `curgen run --preset NAME`.

| Flag | Default | Description |
|---|---|---|
| `-h`, `--help` | — | show this help message and exit |
| `--json` | off | Machine-readable output |

## `curgen new`

With no arguments, lists the scenario templates (see [templates](templates.md)). With a template name, copies it to `PATH` (default `TEMPLATE.yaml` in the current directory) for you to edit, and prints the commands to validate and run it. It never overwrites an existing file unless you pass `--force`.

| Argument | Default | Description |
|---|---|---|
| `-h`, `--help` | — | show this help message and exit |
| `--force` | off | Overwrite PATH if it already exists |
| `--json` | off | List the templates as JSON (only without TEMPLATE) |

## `curgen query`

Runs SQL over a finished run's output via DuckDB. The argument is a **run directory** — the one containing `cur2/` — not the `--output` parent, because `curgen run` creates a timestamped subdirectory per run.

| Argument | Default | Description |
|---|---|---|
| `-h`, `--help` | — | show this help message and exit |
| `--file` | unset | Path to a file containing the SQL query, as an alternative to passing SQL inline |

Every CUR 2.0 Parquet file under `cur2/` is registered as one view named `cur2`. When the run wrote FOCUS output (`curgen run --focus` or `--focus-version`, or `output.focus_enabled: true`), `focus` points at the highest version present and a versioned view (`focus_v1_2`, `focus_v1_4`, `focus_v1_5`) covers each file the run actually wrote.

## `curgen score`

Scores a detector's findings against a completed run's `ground_truth/anomalies.json`. Usage: `curgen score <run_dir> <findings_file> [--window-hours N] [--json] [--min-recall X] [--min-precision X]`. `<run_dir>` is the run directory containing `cur2/` and `ground_truth/`; `<findings_file>` is a `.json` array of objects or a `.csv` file with a header row. Each row needs `timestamp` and may supply `service`, `account_id` and `resource_id`. See [Test anomaly detection](../guides/anomaly-detection.md).

| Flag | Default | Description |
|---|---|---|
| `-h`, `--help` | — | show this help message and exit |
| `--window-hours` | `24.0` | Detection window after each anomaly start, in hours (default: 24) |
| `--json` | off | Machine-readable output |
| `--min-recall` | unset | Minimum recall (0-1); exit 4 when recall is null or below this threshold |
| `--min-precision` | unset | Minimum precision (0-1); exit 4 when precision is null or below this threshold |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Bad scenario, unreadable pricing data, failed simulation, failed query, bad `curgen score` input (missing run, answer key or findings file, or malformed input), or `curgen new` could not write its file |
| 2 | Bad command-line usage, or an unknown preset or template name |
| 3 | `--strict` only: the run completed but a diagnostic fired (a scripted event matched nothing, or a price fell back to a default). Output is still written |
| 4 | `curgen score` only: a `--min-recall` or `--min-precision` threshold was not met, or the ratio is null. The report is still printed |
