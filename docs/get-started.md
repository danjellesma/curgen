# Get started

This takes you from nothing to querying a generated bill.

## Install

CURGen needs Python 3.14 or newer. Install it from PyPI:

```bash
pip install --pre curgen
```

`--pre` is needed while CURGen is in pre-release (versions like `0.4.0rc1`); pip skips
pre-releases without it.

With [uv](https://docs.astral.sh/uv/), `uv tool install curgen` installs it as a command, and
`uvx curgen ...` runs it without installing.

Working from a checkout of the repository instead? Run `uv sync`, then put `uv run` in front of
each `curgen` command on this site.

## First run

See what's available, then run a preset:

```bash
curgen presets
curgen run --preset startup
```

On a terminal you get live progress. When the run ends, a summary shows timing, spend, top
services, output size, the run directory and a query example.

Not sure about `startup`? [Choosing a preset](presets.md) helps you pick.

## Look at the output

`--output` defaults to `./output`. It is a parent directory: each run makes its own timestamped
subdirectory, so runs never overwrite each other.

```
output/
└── <run_dir>/
    ├── cur2/
    │   ├── data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.zstd.parquet
    │   └── metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json
    ├── ground_truth/
    │   ├── ground_truth_YYYY-MM-DD.jsonl
    │   └── anomalies.json      # only when the scenario defines anomalies
    └── manifest.json
```

- **`cur2/`** is the bill, with one Parquet file per calendar month.
- **`ground_truth/`** is the answer key. See
  [Test anomaly detection](guides/anomaly-detection.md).
- **`manifest.json`** records how the run went. Check its `diagnostics` before trusting a run.

The [output format spec](OUTPUT_FORMAT_SPEC.md) describes all of it in detail.

## Query it

`curgen query` runs SQL over a finished run with DuckDB, so there is no database to set up. Point
it at the run directory, the one containing `cur2/`, not at `output/`.

Spend by service:

```bash
curgen query <run_dir> \
    "SELECT line_item_product_code, ROUND(SUM(line_item_unblended_cost), 2) AS cost
     FROM cur2 GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

Spend by day:

```bash
curgen query <run_dir> \
    "SELECT CAST(line_item_usage_start_date AS DATE) AS day,
            ROUND(SUM(line_item_unblended_cost), 2) AS cost
     FROM cur2 GROUP BY 1 ORDER BY 1"
```

All CUR files in the run are one view called `cur2`. Column names are the real CUR 2.0 ones, such
as `line_item_unblended_cost`. The [schema reference](reference/schema.md) lists every column. For
a longer query, keep it in a file and pass `--file analysis.sql` instead of the SQL string.

## Next steps

- [Use the data with your tool](guides/using-the-data.md)
- [Test anomaly detection](guides/anomaly-detection.md)
- [Limitations](limitations.md), so nothing surprises you later
