# CUR-only and FOCUS output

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

## FOCUS

> **Status: experimental.** FOCUS v1.4 output is a preview, not the supported format. CUR 2.0 is
> what CURGen is built for. It currently populates 55 of its 65 pinned columns, models on-demand
> `Usage`, committed-usage and `Purchase` charges, and writes monthly partitions (see
> [FOCUS limits](#focus-limits)). Expect its shape to change.

[FOCUS](https://focus.finops.org/) is a vendor-neutral billing format. CURGen can write v1.4
alongside CUR 2.0:

```bash
curgen run --preset startup --focus
```

This adds a `focus/` directory and a `focus` view for `curgen query`:

```bash
curgen query <run_dir> \
    "SELECT ServiceName, ROUND(SUM(BilledCost), 2) AS cost
     FROM focus GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

The FOCUS columns are in the [schema reference](../reference/schema.md).

Both formats come from the same internal ledger, so their costs agree, and turning FOCUS on never
changes a CUR byte.

### FOCUS limits

- **It is partitioned by month and streams like CUR.** Output is written one calendar month at a
  time to `focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_4.parquet`, with a per-month
  manifest under `focus/metadata/`, and `curgen query` exposes every partition as one `focus`
  view. The renderer expands a window of hours at a time, so peak memory no longer scales with
  the whole run; [Benchmarks](../benchmarks.md#focus-cost) has a measurement. The remaining cost
  is CPU and output size, not memory.
- **It is always hourly**, and it ignores `--fidelity aggregated`.
- **A passing FOCUS validator only proves the structure is right.** On a commitment-free run,
  `EffectiveCost`, `BilledCost`, `ContractedCost` and `ListCost` are equal on every row, and every
  `ChargeCategory` is `Usage`. A run with commitments carries `Usage` and `Purchase` charges,
  `Standard` and `Committed` pricing categories, `Used` and `Unused` commitment statuses, and its
  three cost bases reconcile to the CUR 2.0 totals. EDP, credits, refunds, tax, capacity
  reservations and split cost allocation remain out of scope. Each run writes a `focus/README.md`
  that repeats this.

See [the FOCUS section](../OUTPUT_FORMAT_SPEC.md#1b-focus-v14-opt-in-focus) of the output spec for
details.
