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

## FOCUS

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

- **It doesn't scale like CUR.** It uses far more memory, so avoid it on the largest runs.
  [Benchmarks](../benchmarks.md#focus-cost) has a measurement. If you need FOCUS, start at a small
  size and move up.
- **It is always hourly**, and it ignores `--fidelity aggregated`.
- **It is one file per run**, not split by month.
- **A passing FOCUS validator only proves the structure is right.** CURGen models no commitments
  or discounts, so `EffectiveCost`, `BilledCost`, `ContractedCost` and `ListCost` are equal on
  every row, and every `ChargeCategory` is `Usage`. Each run writes a `focus/README.md` that
  repeats this.

See [the FOCUS section](../OUTPUT_FORMAT_SPEC.md#1b-focus-v14-opt-in-focus) of the output spec for
details.
