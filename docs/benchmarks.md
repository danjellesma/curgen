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
| `scale/large_multi_service` | 20 services (all but Bedrock, Athena and Glue) | 2 weeks | 1,320,219 → 481,369 | 6.1 → 2.2 MB | ~1.0 GB |

`50k_resources` and `100k_resources` have not been re-measured since the monthly-partition and aggregation changes, so
there are no current figures for them.

The default zstd codec cuts CUR size by roughly 90% compared with an equivalent CSV; that gain
belongs to zstd, not to Parquet. Snappy is a compatibility choice and several times larger — see
the [snappy vs zstd measurement](#snappy-vs-zstd-measured-2026-12-10).

## snappy vs zstd — measured 2026-12-10

Snappy was never in the earlier write-settings benchmark, and that sweep's table is not kept in
this repository, so "should we use snappy?" could only be extrapolated from zstd numbers taken on
another host. This section re-measures it: zstd-7 on the host used for this page, alongside
zstd-3, snappy and no codec, on the same 1,587,000-row schema workload that sweep used.

**Environment:** Linux 6.12.117 (Debian GNU/Linux 13 trixie), Intel Core i9-7900X @ 3.30 GHz
(8 visible CPUs), 23.5 GiB RAM, Python 3.12.15 (uv-managed venv); polars 1.44.2, pyarrow 23.0.0,
duckdb 1.5.5. This is a *shared* host: background load average 6–12 from other checkouts' builds
throughout the run, which is why every configuration was written twice and the spread is
reported.

**Protocol delta vs that sweep:** same pinned `cur2_schema()` (131 columns:
78 string / 44 double / 4 timestamp / 5 MAP) at 1,587,000 rows, same row group 262,144, same
record-batch path (`write_batches`), columns chosen by type from the pinned schema, strings
cycling 10,000 / 40 / 20 / 12 / 8 / 3 values, 5 MAP columns carrying 3 entries per row.
Differences:

1. **Two runs per configuration** instead of one, so a spread exists.
2. MAP leaves reuse fixed keys `k0..k2` and cycle 10,000 string (resp. double) values; the
   earlier protocol did not record its MAP value distribution. The consequence is visible in
   absolute size — this host's zstd-7 file is 129.8 MB — while the codec *ratios* agree
   (zstd-3/zstd-7 is 1.034 here), so cross-codec comparisons hold but MB columns from different
   tables should not be differenced.
3. snappy and uncompressed are written with `compression_level=None` (pyarrow raises
   `ArrowInvalid` if a level is set for snappy).
4. The earlier sweep's scan protocol did not record which columns its `sum` covered, so it
   cannot be reproduced exactly; the definition used here is stated below.

Verified workload: **exactly 1,587,000 rows** and 131 top-level columns (136 leaf columns, MAP
columns expanding to key/value leaves) by Parquet metadata; arrow residency 2.04 GiB; 7 record
batches × 262,144 rows, assembled once (4.3 s, excluded from write time) and reused for every
configuration.

**Measurement definitions.** Write time = wall clock of `write_batches(...)` only — table
construction and batch splitting are excluded, as in the table above. File size = bytes / 10⁶.
DuckDB scan = median wall clock of *7* timed queries after one warm-up with `PRAGMA threads=4`,
covering `count(*) + sum(<all 44 double columns>) + GROUP BY <40-vocabulary string column>`
(here `bill_billing_entity`, 40 distinct values).

| Compressor | Codec / level | Write run 1 | Write run 2 | Spread | File size | DuckDB scan run 1 | DuckDB scan run 2 |
|---|---|---|---|---|---|---|---|
| zstd | 7 (**chosen**) | 14.04 s | 12.86 s | 9.2 % | 129.8 MB | 0.216 s | 0.222 s |
| zstd | 3 | 8.39 s | 7.96 s | 5.4 % | 134.2 MB | 0.240 s | 0.223 s |
| snappy | codec default | 7.54 s | 6.85 s | 10.1 % | 708.2 MB | 0.229 s | 0.219 s |
| none (`uncompressed` → pyarrow `none`) | — | 6.05 s | 6.61 s | 9.3 % | 1053.0 MB | 0.121 s | 0.116 s |

Read the spread before the means: within-configuration write times vary 5–10 % on this contended
host, so a difference below ~10 % is not a difference. Medians: zstd-7 13.45 s, zstd-3 8.18 s,
snappy 7.20 s, uncompressed 6.33 s.

Interpretation: **snappy writes 1.9× faster than zstd-7 and is 5.5× larger** (708.2 vs 129.8 MB,
+446 %); against zstd-3 the write win falls to ~14 % for 5.3× the bytes, and snappy is only ~0.9 s
faster than writing no codec at all, so what it saves is a slice of writer CPU while what it costs
is a multiple of the file. **Scans do not separate it from zstd-7**: 0.219–0.229 s vs
0.216–0.222 s over all 44 double columns is a wash, and the no-codec file scans in 0.116–0.121 s
at 8.1× the size — on locally cached storage snappy buys no read speed. The only regime where
snappy's size penalty pays for itself is one where write CPU, not bytes or scan time, is the
binding constraint — which is not the constraint the 2 GB RSS ceiling or the `curgen query` path
imposes. Nothing here argues for leaving zstd-7.

Notes carried forward:

1. **This measurement contradicts an earlier "zstd-7 … is the fastest scan" claim** from the
   write-settings benchmark. Here zstd-7, zstd-3 and snappy all land within ~10 % of each other,
   and the narrower `count(*) + sum(<one double column>) + GROUP BY` variant — the one whose
   magnitude matches that benchmark's 0.007–0.018 s column — measures 0.019–0.023 s for *every*
   configuration, with the no-codec file at ~0.018 s. The 1–2 ms spread among zstd levels in the
   earlier table is below this host's noise. zstd-7 stays the right choice on size; it should not
   be quoted as the scan-time winner on this evidence.
2. **The two scan columns are not comparable.** The earlier benchmark does not record which
   columns its `sum` covered, and its 7–18 ms magnitudes correspond to a single-column sum, not
   the 44-column sum measured here; thread counts also differ (4 here vs the M2 Max run's
   default). Compare codecs within a table, not across tables.
3. **~90 % smaller than CSV is a zstd-7 property, not a Parquet property.** At 5.5× the zstd-7
   size, snappy would be ~45 % smaller than the CSV (`0.10 × 5.46`) — an arithmetic consequence
   of the claim above, **not measured**: no CSV rendering of this workload was timed or sized
   here.
4. **50M-row extrapolation is not measured.** Scaling this workload's bytes linearly
   (1,587,000 rows → 50,000,000) gives ≈22 GB for snappy against ≈4.1 GB for zstd-7. The memory
   ceiling is unaffected either way: the writer is bounded by row-group size, not by file size.
5. Not measured here: compression levels above 19, S3/network read latency (where snappy's extra
   578 MB would work against it, not for it), and the Polars `sink_parquet` path under snappy.

## Ground truth cost

The ground-truth observer re-prices every resource at every hour boundary. On
`scale/10k_resources`, a run took 9.60 s with ground truth and 7.00 s without, about 27% of the
runtime.

## FOCUS cost

FOCUS is streamed and partitioned by calendar month like CUR 2.0, so it does not raise peak memory.
On `scale/10k_resources --fidelity full --no-ground-truth`, measured 2026-12-30 on a 10-core Linux
machine, CUR only took 16.1 s and CUR + FOCUS took 21.7 s. Both peaked near 2.15 GiB and wrote
1,577,000 rows per format. FOCUS values are computed once per billed line item rather than once per
hour, so FOCUS costs most when prices or usage change often.
`tests/test_focus_scale.py` re-runs this scenario and asserts the partition layout and CUR/FOCUS
reconciliation, not RSS.

## Reading these numbers

One resource-hour produces one row per line item, so row count depends on the service mix as well
as on resource count. RDS, for example, produces four rows per resource-hour and DynamoDB three.
[Architecture](architecture.md#scale-characteristics) explains where the remaining limits are.
