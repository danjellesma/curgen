# Architecture

How a CURGen run gets from a scenario file to a Parquet bill. For the output contract itself, see
[OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md); for scenario authoring, see
[scenarios.md](scenarios.md).

Vocabulary used below is defined in [GLOSSARY.md](GLOSSARY.md).

## The shape of a run

```mermaid
flowchart TD
    YAML["scenario.yaml"]
    LOAD["load_scenario()<br/>validate; compile patterns and anomalies<br/>into scripted_events"]
    CFG["ScenarioConfig<br/>seed, accounts, events"]
    DIR["FluxDirector<br/>build world; seed two RNG streams;<br/>precompute stochastic timeline"]

    YAML --> LOAD --> CFG --> DIR

    subgraph CLOCK["SimPy clock — one hour tick"]
        EV["for each scripted event due<br/>_execute_scripted_event"]
        MIX["director/services/ per-service mixin<br/>create / delete / modify / transition"]
        CHOKE["_record_billing_change<br/>the single chokepoint"]
        LEDGER[("IntervalLedger<br/>open and close intervals")]
        NOTIFY["notify observers"]

        EV --> MIX --> CHOKE
        CHOKE --> LEDGER
        CHOKE --> NOTIFY
    end

    DIR --> CLOCK
    LEDGER --> FIN

    FIN["finalize<br/>close all open intervals"]
    EXP["expansion.py<br/>vectorised interval to hourly rows (Polars)"]
    PQ["parquet_writer.py<br/>zstd by default, MAP-typed columns"]

    FIN --> EXP --> PQ

    PQ --> CUR[["cur2/data/BILLING_PERIOD=YYYY-MM/<br/>one file per month<br/>THE BILL"]]
    DIR --> MAN[["manifest.json<br/>metadata + diagnostics"]]

    NOTIFY -.->|"only when enabled"| GT[["ground_truth/ground_truth_DATE.jsonl<br/>THE ANSWER KEY"]]
```

Two things to notice, because they are the non-obvious part:

- **The bill is not written during the run.** Nothing reaches Parquet until `finalize()`. The
  `IntervalLedger` accumulates for the whole simulation and is rendered in one pass at the end.
- **`manifest.json` comes from the director, not an observer.** Observers write CUR and ground truth
  only.

## The four ideas that matter

### 1. Intervals, not snapshots

The obvious way to emit an hourly bill is to wake up every hour and record the state of every
resource. That is `O(resources × hours)`, which is hopeless at 100K resources over a month.

Instead, `_record_billing_change` is the single chokepoint every priced mutation routes
through, and it maintains an **interval ledger** (`billing_interval.py`): an interval opens when
a resource is created or mutates a price-determining attribute, and closes when the next such
mutation happens. The cost of a stable resource is then one interval, not one row per hour.

At `finalize()` the director closes all open intervals and the observers expand the whole ledger
into hourly rows in a single vectorized pass (Polars), rendering to Parquet via pyarrow.

### What an interval actually buys you

One instance, three mutations, two billable stretches. The ledger stores two entries; the bill gets
nine rows.

```mermaid
flowchart TB
    subgraph TL["simulation timeline — one EC2 instance"]
        direction LR
        K1["h0 → h6<br/>m5.large"]
        K2["h6 → h9<br/>modified to m3.medium"]
        K3["h9 → h12<br/>stopped"]
    end

    K1 --> IA["Interval A<br/>ledger entry 1<br/>billing key: m5.large"]
    K2 --> IB["Interval B<br/>ledger entry 2<br/>billing key: m3.medium"]
    K3 --> IC["no entry<br/>is_billable is false"]

    IA --> RA["6 hourly CUR rows<br/>at m5.large rates"]
    IB --> RB["3 hourly CUR rows<br/>at m3.medium rates"]
    IC --> RC["0 rows"]

    RA --> TOT["bill for this instance<br/>across the run"]
    RB --> TOT
```

Three consequences worth internalising:

- A resource that never changes costs **one** ledger entry, not one row per hour. That is where the
  two-orders-of-magnitude speedup comes from.
- The number of *ledger entries* tracks the number of **mutations**; the number of *CUR rows* tracks
  the number of **billable resource-hours**. They are different quantities — don't reason about scale
  with the wrong one.
- Stopping does not create an interval. `is_billable()` gates it, which is the same predicate ground
  truth uses. See [Ground truth](#2-observers-so-the-bill-and-the-answer-key-cannot-disagree).

**Consequence for contributors:** `on_state_change` is a no-op in `CUR2Observer`. If you add a
priced attribute, route the change through `_record_billing_change`. If you add a resource type,
it needs a billing key that `is_billable()` recognises.

The measured payoff is two orders of magnitude fewer ledger records on stable resources.

### 2. Observers, so the bill and the answer key cannot disagree

The same event stream feeds two observers:

- **`CUR2Observer`** — renders the CUR 2.0 bill. 131 pinned columns, of which 121 are in scope.
- **`GroundTruthObserver`** — renders the answer key: a `state_change` record per transition with
  its `cost_delta`, and an `hourly_checkpoint` per hour with the running total.

Because both are driven by the same ledger and the same director, a cost change and the event
that caused it land in the same hour in both outputs. That correlation is the product.

```mermaid
sequenceDiagram
    participant SE as scripted event
    participant D as Director
    participant L as IntervalLedger
    participant C as CUR2Observer
    participant G as GroundTruthObserver
    participant P as cur2 parquet
    participant J as ground_truth JSONL

    SE->>D: hour 240 — stop these RDS instances
    D->>D: transition state via world.update_resource_state
    D->>L: _record_billing_change
    L->>L: close interval at h240, open nothing (not billable)
    D->>C: on_state_change — NO-OP
    D->>G: on_state_change
    G->>G: _calculate_cost_delta → negative hourly rate
    G->>J: append state_change record at hour 240

    Note over C,J: the bill is not written yet — CUR2Observer buffers nothing and does nothing here

    D->>D: end of simulation → finalize
    D->>L: close_all
    L->>C: finalize reads every interval
    C->>C: expansion.py → hourly rows, interval ends at h240
    C->>P: rows for hours 0–239, nothing from 240 on
```

Read the two observer paths as deliberately asymmetric:

| | `CUR2Observer` | `GroundTruthObserver` |
|---|---|---|
| Reacts to events | No — all three handlers are no-ops | Yes — every handler writes a record |
| Reads the ledger | Yes, once, at `finalize()` | No |
| Re-prices resources | No | Yes — every resource, every hour |
| Runtime cost | The expansion pass | ~27% of total run time |
| Can be disabled | No | Yes — `--no-ground-truth` |

The asymmetry is the point: the bill is derived from the ledger, the answer key is derived from
events, and they are independent enough to disagree — which is what makes the cross-check meaningful.

### Do you want ground truth?

```mermaid
flowchart TD
    Q{"Will you check the output against<br/>an expected cost, or grade a detector?"}
    Q -->|"yes — anomaly / cost-change detection"| ON["leave it on<br/>the default"]
    Q -->|"no — load, perf, or scale testing"| OFF["--no-ground-truth<br/>~27% faster"]
    Q -->|"CUR-only dataset to ship"| OFF

    ON --> SAME
    OFF --> SAME
    SAME["cur2/ is<br/>BYTE-FOR-BYTE IDENTICAL either way"]
    SAME --> WHY["asserted by<br/>test_cur_output_identical_with_and_without_ground_truth"]

    ON --> ALSO["+ ground_truth/ JSONL<br/>and anomalies.json when defined"]
```

If you are unsure, leave it on. Turning it off is a pure performance decision and never changes the
bill — asserted by `tests/test_cli.py::test_cur_output_identical_with_and_without_ground_truth`.

A third observer, **`FocusObserver`**, renders FinOps FOCUS from the same ledger: one or more
selected spec versions (v1.2 / v1.4 / v1.5, default v1.5) from a single expansion. It is
opt-in (`curgen run --focus`, or `--focus-version`), never changes CUR output, and like CUR 2.0
writes one file per calendar month and per requested version, expanding one window of hours at a
time so memory stays flat.

### 3. Determinism is engineered, not hoped for

Reproducibility is a hard requirement, and it constrains the design in ways that are easy to
violate by accident:

- Two seeded generators: `Random(seed)` for the world, `Random(seed + 1)` for the stochastic
  planner, so stochastic configuration cannot shift resource IDs.
- The hour-tick process is registered before the stochastic process. Reversing them changes
  event interleaving.
- Observers may not draw from the world generator. If they do, every later draw shifts and
  attaching an observer changes the bill.
- State changes go through `world.update_resource_state()`, which also records EC2 state
  transitions.

`tests/test_golden.py` and `tests/test_scenario_determinism.py` enforce all of this. See the
Determinism section of `CONTRIBUTING.md` at the repository root.

## Where things live

| Path | Role |
|---|---|
| `scenario.py` | YAML → validated `ScenarioConfig`; compiles patterns and anomalies |
| `patterns.py` | Schedule compiler: patterns and anomalies → `scripted_events` |
| `stochastic.py` | Turns `stochastic_events` config into a precomputed timeline |
| `models.py` | Every resource type and its state enum |
| `director/core.py` | The SimPy loop, the dispatcher, the notification chokepoints |
| `director/services/*.py` | One mixin per service: create/delete/modify/transition |
| `world.py` | Resource storage |
| `billing_interval.py` | `IntervalLedger` and billing-key arithmetic |
| `pricing.py` | `price_<svc>()` — decomposed `LineItem`s per service |
| `expansion.py` | Expands closed intervals into hourly CUR/FOCUS line items |
| `observers/` | Renderers: CUR 2.0, FOCUS, ground truth |
| `parquet_writer.py` | Parquet output (zstd by default, configurable codec) with MAP-typed columns |
| `cli.py` | Argument parsing, observer registration, the `query` subcommand |

## Scale characteristics

Intervals rather than snapshots is what makes 100K resources over a month feasible. The
remaining cost is the eager prologue in `CUR2Observer.finalize`, which materializes all rows
before writing — that is the current ceiling, and streaming it is tracked as future work.

Row counts, not just wall-clock, are the thing to watch: one resource-hour with a decomposed
bill emits **one row per line item**, so RDS produces four rows per resource-hour (instance,
storage, IOPS, backup) and DynamoDB three.

## Further reading

- [OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md) — schemas, ground-truth records, manifest
- [scenarios.md](scenarios.md) — authoring reference
- [Contributing](contributing.md) — setup, and where to find invariants, adding a service and
  determinism rules
- `docs/reference/` — generated CLI, action, selector, pricing and schema references