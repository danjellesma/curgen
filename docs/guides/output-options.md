# Output options: CUR-only, FOCUS and split cost

## CUR only

If you just need bills and don't care about the answer key, skip it:

```bash
curgen run --preset medium --no-ground-truth
```

The ground-truth step re-prices every resource at every hour boundary, so skipping it saves real
time. [Benchmarks](../benchmarks.md#ground-truth-cost) has a measurement.

The CUR itself doesn't change. It is rendered separately from the answer key, so the Parquet is
byte-for-byte identical either way, and a test asserts that.

To make a scenario CUR-only by default, set `output.ground_truth_enabled: false` in its YAML. The
`--ground-truth` and `--no-ground-truth` flags always win over that setting.

With commitments, CUR 2.0 renders commitment line items both hourly and under
`--fidelity aggregated`. Allocation is always hourly; only rendering rolls up, and `RIFee` stays
monthly. FOCUS renders the same commitments.

## Split cost allocation

CUR 2.0 can attribute a container host's cost to the pods or tasks that ran on it, the way AWS's
split cost allocation data does. It is **off by default**:

```bash
curgen run --preset kubernetes --split-cost-allocation
```

In a scenario, set `output.split_cost_allocation: true`; `--no-split-cost-allocation` forces it
off. The `kubernetes` preset has it on, because it runs both an EKS estate and a small ECS-on-EC2
batch fleet.

What you get, per host hour:

- **One row per pod on an EKS node group**, per vCPU and GB hour. The node group's nodes bill as
  aggregated `AmazonEC2` `BoxUsage` line items, so each split row's
  `split_line_item_parent_resource_id` is the node-group ARN.
- **One row per task on an EC2 instance tagged `ecs-cluster`**, per vCPU and GB hour. The tag is
  what ties an instance to a cluster, and the instance's own `i-…` ID is the parent. A Fargate
  service's tasks already bill as their own rows, so they are not split.

Every split row is an `AmazonEKS` or `AmazonECS` `Usage` line item with all cost and rate columns
zero, and the eleven `split_line_item_*` columns filled in: the parent resource, the reserved,
actual and split usage, the split ratio, and the split and unused cost for the unblended, net and
public on-demand bases. `Σ(split_cost + unused_cost)` for one host hour equals that host hour's
**amortized (effective) cost** — what its own rows bill, so a Reserved Instance or Savings Plan
covering the host is carried through at what it actually cost — and the `net_` columns use the net
effective figures, so a scenario [`discount`](../scenarios.md#discount) lowers the net split while the
gross one stays put. Grouping by pod or task therefore still totals the host's cost, and because the
rows cost nothing, invoice totals, ground truth and FOCUS output are unchanged.

The workload inventory is synthesized: pods, their request sizes and their per-hour usage are
derived from the scenario seed and the host's resource ID, and ECS tasks from each service's
running count, CPU and memory. See [Limitations](../limitations.md#cost-model) for what that
implies and what is deliberately not modelled.

## FOCUS

[FOCUS](https://focus.finops.org/) is a vendor-neutral billing format. CURGen can write v1.4 and
v1.5 alongside CUR 2.0. `--focus` writes **v1.5** (the latest, 69 columns) by default:

```bash
curgen run --preset startup --focus
```

Pin the older version for tooling that has not caught up with `--focus-version`:

```bash
curgen run --preset startup --focus-version 1.4
```

The flag is repeatable, and both files come from one ledger expansion, so you can write both:

```bash
curgen run --preset startup --focus-version 1.4 --focus-version 1.5
```

`--focus-version` implies `--focus`; `--no-focus` still turns FOCUS off. In a scenario, set
`output.focus_versions: ["1.4", "1.5"]` instead (it needs `output.focus_enabled: true`; the
default is `["1.5"]`).

Rows are hourly by default. For one row per UTC day, ask for daily granularity:

```bash
curgen run --preset startup --focus --focus-granularity daily
```

`--focus-granularity` implies `--focus` too, and `--no-focus` still wins. In a scenario, set
`output.focus_granularity: daily`. Daily rolls each one-hour charge period up to its UTC day,
including commitment-covered, unused-commitment and hourly recurring rows; a one-off purchase or a
monthly fee stays as it is. Totals are unchanged: sum either file and you get the same costs and
quantities.

This adds a `focus/` directory with `curgen-focus-v1_5.parquet` (or `curgen-focus-v1_4.parquet` for
the pinned version) in each monthly partition, and a `focus` view for `curgen query`:

```bash
curgen query <run_dir> \
    "SELECT ServiceName, ROUND(SUM(BilledCost), 2) AS cost
     FROM focus GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

The `focus` view points at the highest version present; `focus_v1_4` and `focus_v1_5` pin one
explicitly when both files exist.

The FOCUS columns are in the [schema reference](../reference/schema.md).

Both formats come from the same internal ledger, so their costs agree, and turning FOCUS on never
changes a CUR byte.

### FOCUS limits

- **It is partitioned by month and streams like CUR.** Output is written one calendar month at a
  time to `focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_5.parquet` (default), with a
  per-month manifest under `focus/metadata/`, and `curgen query` exposes each version's
  partitions as `focus_v1_4` / `focus_v1_5` plus a `focus` view over the highest. The renderer expands a window of hours at a time, so peak memory no longer scales with
  the whole run; [Benchmarks](../benchmarks.md#focus-cost) has a measurement. The remaining cost
  is CPU and output size, not memory.
- **Granularity is its own choice.** FOCUS does not follow `--fidelity aggregated`. It is hourly
  by default, and `--focus-granularity daily` (or `output.focus_granularity: daily`) rolls each
  one-hour charge period up to its UTC day. The two settings are independent: either can be daily
  without the other, and daily FOCUS keeps the same totals as hourly FOCUS.
- **Asking for more versions costs more files, not another pass.** The ledger is expanded (and any
  commitment allocation run) once per period; each requested version then adds one Arrow table
  build and one file write, and both files carry identical rows and costs.
- **A passing FOCUS validator only proves the structure is right.** On a commitment-free run,
  `EffectiveCost`, `BilledCost`, `ContractedCost` and `ListCost` are equal on every row unless the
  scenario declares a [`discount`](../scenarios.md#discount) or a credit, and every `ChargeCategory`
  is `Usage`. A run with commitments carries `Usage` and `Purchase` charges, `Standard` and
  `Committed` pricing categories, `Used` and `Unused` commitment statuses, and its three cost bases
  reconcile to the CUR 2.0 totals. A scenario that declares a discount is modelled as reduced
  pricing inside each charge, and one that declares credits, refunds or tax also carries the
  `Credit`, `Adjustment` and `Tax` charge categories. Capacity reservations and split cost
  allocation remain out of scope; their columns are present but null.
  Each run writes a `focus/README.md` that repeats this and names the version(s) written, and
  [Known gaps](../OUTPUT_FORMAT_SPEC.md#known-gaps) has the full list.
- **It is off by default.** FOCUS adds CPU time and output size to every run, and most CURGen
  users only need CUR 2.0, so it stays opt-in.

See [the FOCUS section](../OUTPUT_FORMAT_SPEC.md#1b-focus-v14-v15-opt-in-focus) of the output
spec for details.
