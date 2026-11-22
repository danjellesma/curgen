<p align="center">
  <a href="https://github.com/AOTCLabs/curgen">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AOTCLabs/curgen/main/docs/assets/curgen-logo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/AOTCLabs/curgen/main/docs/assets/curgen-logo-light.svg">
      <img src="https://raw.githubusercontent.com/AOTCLabs/curgen/main/docs/assets/curgen-logo-light.svg" alt="CURGen" width="420">
    </picture>
  </a>
</p>

# CURGen

CURGen generates synthetic AWS Cost and Usage Report (CUR) data, along with an answer key saying
exactly what caused every cost change. Use it to build and test FinOps, DevOps and cost-monitoring
tools without an AWS account or weeks of real billing data.

It simulates infrastructure over time: resources are created, scaled and torn down, and cost
follows from that. Runs are deterministic and work offline.

## Quick start

CURGen needs Python 3.14 or newer. It is in pre-release, so pip needs `--pre`:

```bash
pip install --pre curgen
curgen run --preset startup
```

Or run it without installing, using [uv](https://docs.astral.sh/uv/):
`uvx curgen run --preset startup`.

You get live progress, then a summary with timing, spend, top services, output size and the run
directory. Query that directory with SQL:

```bash
curgen query <run_dir> \
    "SELECT line_item_product_code, ROUND(SUM(line_item_unblended_cost), 2) AS cost
     FROM cur2 GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

`curgen presets` lists the other presets, from `solo` to `enterprise`, plus workload presets such
as `serverless`, `kubernetes` and `cost-spike`.

## What you get

| Output | What it is |
|---|---|
| `cur2/` | CUR 2.0 Parquet in the AWS export layout, one file per calendar month |
| `ground_truth/` | The answer key: every cost change, plus labelled anomalies when the scenario defines them |
| `manifest.json` | Run metadata and diagnostics |
| `focus/` | FOCUS v1.4 Parquet, only with `--focus` |

## Limitations

Every row is on-demand usage: there are no Savings Plans, Reserved Instances, credits or tax.
Prices are a dated snapshot, not live. FOCUS output uses much more memory than CUR, so it has
scale limits. See [Limitations](https://github.com/AOTCLabs/curgen/blob/main/docs/limitations.md)
for the full list and the 21 services covered.

## Documentation

| Page | For |
|---|---|
| [Get started](https://github.com/AOTCLabs/curgen/blob/main/docs/get-started.md) | Install, first run, look at the output, query it |
| [Presets](https://github.com/AOTCLabs/curgen/blob/main/docs/presets.md) | Choosing a size or workload |
| [Use the data with your tool](https://github.com/AOTCLabs/curgen/blob/main/docs/guides/using-the-data.md) | DuckDB, Polars, pyarrow and Athena-style flows |
| [Test anomaly detection](https://github.com/AOTCLabs/curgen/blob/main/docs/guides/anomaly-detection.md) | Scoring a detector against ground truth |
| [CUR-only and FOCUS output](https://github.com/AOTCLabs/curgen/blob/main/docs/guides/output-options.md) | Output options and their costs |
| [Simulate a longer period](https://github.com/AOTCLabs/curgen/blob/main/docs/guides/longer-periods.md) | `--days`, `--start` and row counts |
| [Write your own scenarios](https://github.com/AOTCLabs/curgen/blob/main/docs/scenarios.md) | Scenario YAML and the shipped scenarios |
| [Output format spec](https://github.com/AOTCLabs/curgen/blob/main/docs/OUTPUT_FORMAT_SPEC.md) | The output contract |
| [Architecture](https://github.com/AOTCLabs/curgen/blob/main/docs/architecture.md) | How a run works |
| [CLI reference](https://github.com/AOTCLabs/curgen/blob/main/docs/reference/cli.md) | Every flag, default and exit code |
| [Generated reference](https://github.com/AOTCLabs/curgen/blob/main/docs/reference/schema.md) | Schema, actions, selectors and pricing |

## Contributing

See [CONTRIBUTING.md](https://github.com/AOTCLabs/curgen/blob/main/CONTRIBUTING.md), the
[roadmap](https://github.com/AOTCLabs/curgen/blob/main/docs/roadmap.md),
[SECURITY.md](https://github.com/AOTCLabs/curgen/blob/main/SECURITY.md) and the
[Code of Conduct](https://github.com/AOTCLabs/curgen/blob/main/CODE_OF_CONDUCT.md).

## License and trademarks

Apache-2.0. See [LICENSE](https://github.com/AOTCLabs/curgen/blob/main/LICENSE).

CURGen is an independent project and is not affiliated with, endorsed by or sponsored by Amazon
Web Services. AWS and the AWS service names used here are trademarks of Amazon.com, Inc. or its
affiliates. Prices come from the public AWS Price List.
