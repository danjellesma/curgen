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

For one granularity throughout, ask CUR 2.0 for daily rows:

```bash
curgen run --preset startup --cur-granularity daily
```

`output.cur.granularity: daily` does the same in a scenario. It rolls every hourly row up to its
UTC day in every billing period, including commitment-covered usage, unused commitment, hourly
recurring fees and split cost allocation rows. It wins over `--fidelity aggregated` and
`hourly_window_days`; one-off and longer rows (`Fee`, `SavingsPlanUpfrontFee`, `RIFee`, credits,
refunds, tax, support and monthly Marketplace fees) pass through unchanged. Totals reconcile with
the hourly run and the default `hourly` output is unchanged.

## Split cost allocation

CURGen can attribute a container host's cost to the pods or tasks that ran on it, the way AWS's
split cost allocation data does. It is **off by default**:

```bash
curgen run --preset kubernetes --split-cost-allocation
```

In a scenario, set `output.split_cost_allocation: true`; `--no-split-cost-allocation` forces it
off. The `kubernetes` preset has it on, because it runs both an EKS estate and a small ECS-on-EC2
batch fleet.

What you get in CUR 2.0, per host hour:

- **One row per pod on an EKS node group**, per vCPU and GB hour. The node group's nodes bill as
  aggregated `AmazonEC2` `BoxUsage` line items, so each split row's
  `split_line_item_parent_resource_id` is the node-group ARN.
- **One row per task on an EC2 instance tagged `ecs-cluster`**, per vCPU and GB hour. The tag is
  what ties an instance to a cluster, and the instance's own `i-…` ID is the parent. A Fargate
  service's tasks already bill as their own rows, so they are not split.

Every split row is an `AmazonEKS` or `AmazonECS` `Usage` line item with all gross cost and gross
rate columns zero (its line-item net columns are null unless a discount is declared, and its split
`net_` pair follows the host basis), operation `EKSPod-EC2` (EKS pod) or `ECSTask-EC2` (ECS task),
and the eleven
`split_line_item_*` columns filled in: the parent resource, the reserved,
actual and split usage, the split ratio, and the split and unused cost for the unblended, net and
public on-demand bases. `Σ(split_cost + unused_cost)` for one host hour equals that host hour's
**amortized (effective) cost** — what its own rows bill, so a Reserved Instance or Savings Plan
covering the host is carried through at what it actually cost — and the `net_` columns use the net
effective figures, so a scenario [`discount`](../scenarios.md#discount) lowers the net split while the
gross one stays put. Grouping by pod or task therefore still totals the host's cost, and because the
rows cost nothing, invoice totals and ground truth are unchanged.

With `--focus` as well, FOCUS reports the same split the way its spec asks: the host's charge is
replaced by one row per pod or task plus one for unused capacity. `ResourceId` is still the host and
`AllocatedResourceId` is the pod or task. The rows carry the money, so FOCUS totals do not change
either, but there are many more rows. This finds what each workload cost, with unused capacity as
its own line:

```sql
SELECT ResourceId, coalesce(AllocatedResourceName, 'unused') AS workload,
       sum(EffectiveCost) AS cost
FROM focus WHERE AllocatedMethodId IS NOT NULL GROUP BY 1, 2 ORDER BY cost DESC
```

See [Split cost allocation charges](../OUTPUT_FORMAT_SPEC.md#split-cost-allocation-charges) for the
columns and the method.

The workload inventory is synthesized: pods, their request sizes and their per-hour usage are
derived from the scenario seed and the host's resource ID, and ECS tasks from each service's
running count, CPU and memory. See [Limitations](../limitations.md#cost-model) for what that
implies and what is deliberately not modelled.

## Restated bill

AWS rewrites an open billing period many times before it closes, and can keep updating it for a
while afterwards. Late usage rows arrive, period-level credits, refunds, tax and support fees only
show up at the close, and `bill_invoice_id` is null until the final version — so a pipeline
that assumes one immutable file per month breaks when the same partition changes. CUR 2.0 can
replay that lifecycle as an opt-in **restated bill**:

```bash
curgen run --preset startup --restated-bill
```

In a scenario, set `output.cur.restated_bill.enabled: true` (off by default);
`--no-restated-bill` forces it off. The CLI flags override only `enabled`; the remaining knobs are
scenario-only:

- `snapshot_interval_hours` (default `24`, range 1–744)
- `late_arrival_lag_hours` (default `6`, range 0–8760)
- `service_lag_hours` (default `{}`, mapping `line_item_product_code` to a lag in hours, 0–8760,
  that overrides `late_arrival_lag_hours` for that product code)
- `post_close_days` (default `3`, range 0–14)

Each billing period is written as several dated versions ("executions") in AWS Data Exports'
create-new delivery layout. Snapshot times come from the simulated calendar: the schedule starts
at `max(period_start, sim_start)`, with intra-period snapshots every `snapshot_interval_hours`
strictly after that start (so nothing is written before simulation start and the start instant
itself is not emitted), a close snapshot at the period end, and a final snapshot `post_close_days`
after close (colliding times are deduplicated). A usage row appears in a
non-final snapshot once `line_item_usage_end_date + lag(product_code) <= snapshot time`, with
daily-aggregated rows using their daily end; `Purchase` rows count from one hour after their
usage start, however long their interval is; period-tail rows (credits, refunds, tax and the
support plan fee with its discount row) appear only from the close snapshot onward. Non-final
snapshots have `bill_invoice_id = null`; the final snapshot is the complete normal output, invoice
IDs and all.

The data and manifest of each execution live in their own folder,
`cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-00001.<codec>.parquet`
and the matching `cur2/metadata/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-Manifest.json`;
each manifest uses the standard CUR 2.0 manifest keys (with `dataFiles` full URIs pointing into the
execution folder and `executionId` a deterministic UUID) plus `snapshotTime`, `final` and `invoiced`.
The top-level manifest at
the old path stays a **latest pointer** to the final execution, and there is no bare data file at
the old path. `cur2_parquet_files` decides per billing period: a restated period uses only the
files listed in its latest pointer `cur2/metadata/BILLING_PERIOD=.../curgen-cur2-Manifest.json`
(never globbing the snapshot execution folders), and raises a clear error naming the period and
saying `incomplete restated-bill output; latest manifest missing` if that pointer is absent;
default-layout periods keep reading via their manifest or a per-period glob as before. `curgen
query` and other readers therefore see only the latest (final) version.

The final version equals today's normal output row for row, default-off output is byte-identical,
and FOCUS and ground truth are unchanged. It composes with `--fidelity aggregated` and
`--cur-granularity daily` (daily rows use their daily end) and `--jobs`, where `--jobs 1` and
`--jobs N` produce byte-identical output.

See [Restated bill (opt-in)](../OUTPUT_FORMAT_SPEC.md#restated-bill-opt-in) in the output spec for
the schedule, visibility rule, manifest fields and exact path patterns.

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

To test a tool that reads AWS's own FOCUS export, ask for 1.2. It follows the published schema of
AWS's `FOCUS_1_2_AWS` table, `x_` columns and data types included, and it leaves host charges
unsplit even when [split cost allocation](../OUTPUT_FORMAT_SPEC.md#split-cost-allocation-charges)
is on:

```bash
curgen run --preset startup --focus-version 1.2
```

[FOCUS 1.2: the AWS export table](../OUTPUT_FORMAT_SPEC.md#focus-12-the-aws-export-table) lists the
differences and the values AWS does not document.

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

This adds a `focus/` directory with `curgen-focus-v1_5.zstd.parquet` (or the file of
the version you chose) in each monthly partition, and a `focus` view for `curgen query`:

```bash
curgen query <run_dir> \
    "SELECT ServiceName, ROUND(SUM(BilledCost), 2) AS cost
     FROM focus GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

The `focus` view points at the highest version present; `focus_v1_2`, `focus_v1_4` and
`focus_v1_5` pin one explicitly when several files exist.

To write another codec, set `output.focus.compression` in the scenario; the codec in the
filename follows it. See [`output`](../scenarios.md#output).

The FOCUS columns are in the [schema reference](../reference/schema.md).

Both formats come from the same internal ledger, so their costs agree, and turning FOCUS on never
changes a CUR byte.

### FOCUS limits

- **It is partitioned by month and streams like CUR.** Output is written one calendar month at a
  time to `focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_5.zstd.parquet` (default), with a
  per-month manifest under `focus/metadata/`, and `curgen query` exposes each version's
  partitions as a versioned view plus a `focus` view over the highest. The renderer expands a window of hours at a time, so peak memory no longer scales with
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
  `Credit`, `Adjustment` and `Tax` charge categories. Capacity reservations remain out of scope;
  their columns are present but null. The `Allocated*` columns are filled only with
  [split cost allocation](#split-cost-allocation) on.
  Each run writes a `focus/README.md` that repeats this and names the version(s) written, and
  [Known gaps](../OUTPUT_FORMAT_SPEC.md#known-gaps) has the full list.
- **It is off by default.** FOCUS adds CPU time and output size to every run, and most CURGen
  users only need CUR 2.0, so it stays opt-in.

See [the FOCUS section](../OUTPUT_FORMAT_SPEC.md#1b-focus-v12-v14-v15-opt-in-focus) of the output
spec for details.
