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

FOCUS is now streamed and partitioned by calendar month like CUR 2.0, so it no longer raises peak
memory. On `scale/10k_resources --fidelity full --no-ground-truth`, CUR-only took 25.2 s and
peaked at 1.37 GB (13.8 MB, 1,577,000 rows); CUR + FOCUS took 57.0 s and also peaked at 1.37 GB
(13.8 MB CUR + 10.4 MB FOCUS, 1,577,000 rows each). Rendering FOCUS adds CPU and output size, not
memory; the old 4.55 GB figure described the pre-streaming renderer.
`tests/test_focus_scale.py` re-runs this scenario and asserts the partition layout and CUR/FOCUS
reconciliation, not RSS.

## Reading these numbers

One resource-hour produces one row per line item, so row count depends on the service mix as well
as on resource count. RDS, for example, produces four rows per resource-hour and DynamoDB three.
[Architecture](architecture.md#scale-characteristics) explains where the remaining limits are.
