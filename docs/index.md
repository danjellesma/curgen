# CURGen

CURGen generates synthetic AWS Cost and Usage Report (CUR) data that looks like a real bill, along
with a record of exactly what caused every cost change in it.

## Why

Building FinOps or DevOps tooling means you need billing data. Real CUR data takes weeks to pile
up, needs an AWS account, and is usually too sensitive to put in a test fixture. Hand-written
fixtures are small and go stale, and nothing in them tells you what your tool should have found.

CURGen simulates infrastructure over time. Resources are created, scaled and torn down, and cost
follows from that. Each run also writes **ground truth**, an answer key that says which change
produced which cost change, so you can check your tool's output instead of eyeballing it.

No AWS account is needed, and it runs offline.

## 30-second example

With Python 3.12 or newer:

```bash
pip install --pre curgen
curgen run --preset startup
```

CURGen is in pre-release, which is why pip needs `--pre`.

You get live progress, then a summary with timing, spend, top services, output size and a query
you can paste. The summary also prints the run directory, so use that path here:

```bash
curgen query <run_dir> \
    "SELECT line_item_product_code, ROUND(SUM(line_item_unblended_cost), 2) AS cost
     FROM cur2 GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

## What you get

| Output | What it is |
|---|---|
| CUR 2.0 Parquet | One Parquet file per calendar month (zstd by default), in the AWS export layout, using the real column names |
| Ground truth | JSONL records of every cost change, plus labelled anomalies when the scenario defines them |
| `manifest.json` | Run metadata and diagnostics |
| FOCUS Parquet | Optional, with `--focus`. v1.5 by default, v1.4 selectable |

The same seed gives the same output, so a run works as a regression fixture.

## Where to go next

- [Get started](get-started.md) takes about five minutes.
- [Presets](presets.md) help you pick a size and workload.
- [Run and customize a scenario](guides/running-scenarios.md) shows how to go beyond the presets,
  starting from a template.
- [Use the data with your tool](guides/using-the-data.md) covers loading it elsewhere.
- [Limitations](limitations.md) lists where the output differs from a real CUR. Read it before you
  rely on the numbers.

CURGen is an independent project and is not affiliated with, endorsed by or sponsored by Amazon
Web Services. AWS and the AWS service names used here are trademarks of Amazon.com, Inc. or its
affiliates.
