# Benchmarks

The scenarios in `scenarios/scale/` exist to test performance and memory. Row counts are the point,
not behaviour. For everyday use, the [presets](presets.md) are a better starting point.

```bash
curgen run --scenario scenarios/scale/1k_resources.yaml --no-ground-truth
```

All of these scenarios set `output.cur.aggregation_enabled: true`, so they write daily rows before
the last `hourly_window_days` days. Pass `--fidelity full` for hourly throughout.

## Measured results

The figures below are earlier measurements carried over from the project README. They were not
re-run for this page, and your hardware will differ. All are CUR only (`--no-ground-truth`).

| Scenario | Resources | Duration | Rows (full → aggregated) | CUR size (full → aggregated) | Peak RSS (full) |
|---|---|---|---|---|---|
| `scale/1k_resources` | 1K | 1 week | 157,700 → 67,900 | 0.7 → 0.4 MB | 460 MB |
| `scale/10k_resources` | 10K | 1 week | 1,577,000 → 679,000 | 10.1 → 4.4 MB | ~1.0 GB |
| `scale/large_multi_service` | 20 services (all but Bedrock) | 2 weeks | 1,320,219 → 481,369 | 6.1 → 2.2 MB | ~1.0 GB |

`50k_resources` and `100k_resources` have not been re-measured since the monthly-partition and aggregation changes, so
there are no current figures for them.

Parquet with zstd cuts CUR size by roughly 90% compared with an equivalent CSV.

## Ground truth cost

The ground-truth observer re-prices every resource at every hour boundary. On
`scale/10k_resources`, a run took 9.60 s with ground truth and 7.00 s without, about 27% of the
runtime.

## FOCUS cost

On `scale/10k_resources`, `--focus` raised peak memory from 1.10 to 4.55 GB and run time from 7 to
22 s. Avoid it on `scale/50k_resources` and `scale/100k_resources`.

## Reading these numbers

One resource-hour produces one row per line item, so row count depends on the service mix as well
as on resource count. RDS, for example, produces four rows per resource-hour and DynamoDB three.
[Architecture](architecture.md#scale-characteristics) explains where the remaining limits are.
