<p align="center">
  <a href="https://github.com/danjellesma/curgen">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://github.com/danjellesma/curgen/raw/main/docs/assets/curgen-logo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="https://github.com/danjellesma/curgen/raw/main/docs/assets/curgen-logo-light.svg">
      <img src="https://github.com/danjellesma/curgen/raw/main/docs/assets/curgen-logo-light.svg" alt="CURGen" width="420">
    </picture>
  </a>
</p>

<p align="center">
  <a href="https://pypi.org/project/curgen/"><img src="https://badgen.net/pypi/v/curgen" alt="PyPI version"></a>
  <a href="https://pypi.org/project/curgen/"><img src="https://badgen.net/pypi/python/curgen" alt="Python versions"></a>
  <a href="https://github.com/danjellesma/curgen/actions/workflows/ci.yml"><img src="https://github.com/danjellesma/curgen/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://danjellesma.github.io/curgen/"><img src="https://badgen.net/badge/docs/danjellesma.github.io/blue" alt="Docs"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/danjellesma/curgen"><img src="https://api.scorecard.dev/projects/github.com/danjellesma/curgen/badge" alt="OpenSSF Scorecard"></a>
  <a href="https://github.com/danjellesma/curgen/blob/main/LICENSE"><img src="https://badgen.net/badge/license/Apache-2.0/blue" alt="License: Apache-2.0"></a>
</p>

# CURGen

Enterprise-grade AWS billing data for people who build FinOps tools. CURGen is an open-source
generator for synthetic AWS Cost and Usage Report (CUR 2.0) and optional FOCUS data across
multiple services. Production CUR exports are private and realistic billing fixtures are hard to
build by hand, so CURGen gives independent FinOps builders and DevOps teams adding cost features
enterprise-scale data to build and test against without an AWS account.

It simulates infrastructure over time: resources are created, scaled and torn down, and usage and
cost follow from that. Each run also writes a ground-truth answer key recording what caused every
cost change, for testing cost attribution and anomaly detection. Runs are deterministic and work
offline.

<p align="center">
  <img src="https://github.com/danjellesma/curgen/raw/main/docs/assets/curgen-generating.svg" alt="CURGen turning a scenario file into a synthetic AWS Cost and Usage Report" width="100%">
</p>

## Quick start

CURGen needs Python 3.12 or newer:

```bash
pip install curgen
curgen run --preset startup
```

Or run it without installing, using [uv](https://docs.astral.sh/uv/):
`uvx curgen run --preset startup`.

You get live progress, then a summary with timing, spend, top services, output size and the run
directory:

```text
$ curgen run --preset startup
CURGen v0.10.0  startup (preset)
  Period       2026-10-01 to 2026-10-31 (30 days)
  Estate       3 accounts, 1 region
  Seed         102
  Output       output/startup_preset_20261220T144901Z

   25%  day 8 11:00  141 resources  elapsed 0:00
   50%  day 15 23:00  172 resources  elapsed 0:01
   75%  day 23 11:00  209 resources  elapsed 0:01
Writing output files (this can take a while)...

Done in 2.1s  (setup 0.1s, simulate 1.0s, write 1.1s)
  Resources    239
  CUR rows     113,168  (5.4 MB on disk)
  Spend        $12,839 total, about $13,018/month
  Top services AmazonEC2 $6,334 (49%), AmazonRDS $2,064 (16%), AmazonCloudWatch $1,548 (12%)
  Stochastic churn: 6 random removals found nothing eligible
  Output       /home/user/curgen-demo/output/startup_preset_20261220T144901Z

Try it:
  curgen query /home/user/curgen-demo/output/startup_preset_20261220T144901Z 'SELECT product_servicecode, round(sum(line_item_unblended_cost), 2) AS cost FROM cur2 GROUP BY 1 ORDER BY cost DESC LIMIT 10'
```

Query that directory with SQL:

```bash
curgen query <run_dir> \
    "SELECT line_item_product_code, ROUND(SUM(line_item_unblended_cost), 2) AS cost
     FROM cur2 GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
```

Grade a cost-anomaly detector against a run's labelled incidents:

```bash
curgen score <run_dir> <findings.json>
```

It accepts findings as JSON or CSV and reports recall, precision, F1 and time to detect; see
[Test anomaly detection](https://github.com/danjellesma/curgen/blob/main/docs/guides/anomaly-detection.md).

### Explore a run in your browser

[CURViz](https://github.com/danjellesma/curviz), CURGen's sister project, opens a run in a local
cost explorer with trends, breakdowns, tags, resources and commitments. Nothing is uploaded.

```bash
uvx curviz <run_dir>
```

Point it at a single run directory, not at `./output`, which holds every run. CURViz shows the
CUR 2.0 data. It doesn't show the ground truth or FOCUS files.

`curgen presets` lists the other presets, from `solo` to `enterprise`, plus workload presets such
as `serverless`, `kubernetes` and `cost-spike`. When none fits, `curgen new`
lists templates you can copy and edit into your own scenario.

## What you get

| Output | What it is |
|---|---|
| `cur2/` | CUR 2.0 Parquet in the AWS export layout, one file per calendar month |
| `ground_truth/` | The answer key: every cost change, plus labelled anomalies and the contract terms and invoice totals when the scenario has them |
| `manifest.json` | Run metadata and diagnostics |
| `focus/` | FOCUS v1.2, v1.4 or v1.5 Parquet in monthly partitions (default v1.5) — only with `--focus` |

## Limitations

EC2, RDS, ElastiCache, OpenSearch and Redshift Reserved Instances, DynamoDB reserved capacity and
Compute/EC2-Instance Savings Plans are modelled, as are convertible RI exchanges, EC2 On-Demand
Capacity Reservations, EBS snapshots, hourly and monthly AWS Marketplace subscriptions, scenario-level EDP/private
discounts, credits, refunds and tax, AWS Support plan fees, RDS and EKS extended support, inter-AZ
and inter-region data transfer and opt-in split cost allocation for EKS and ECS. These are declared per scenario,
not generated. EC2 Spot is also declared by the scenario (CURGen has no published Spot price
source) with optional deterministic daily price variation and scripted interruptions.
Non-EC2 usage follows a weekly and business-hours demand curve by default, in New York time.
Spot-managed EKS/ECS capacity is not modelled. Prices are a dated snapshot, not live. FOCUS output is opt-in and defaults to v1.5
(69 columns; `--focus-version` also selects v1.4 with 65, or v1.2 with the 60 columns of the
table AWS Data Exports writes). It leaves null the
columns for features its FOCUS renderer does not model (contracts, corrections); see its
[known gaps](https://github.com/danjellesma/curgen/blob/main/docs/OUTPUT_FORMAT_SPEC.md#known-gaps).
See [Limitations](https://github.com/danjellesma/curgen/blob/main/docs/limitations.md)
for the full list and the 25 services covered.

## Documentation

| Page | For |
|---|---|
| [Get started](https://github.com/danjellesma/curgen/blob/main/docs/get-started.md) | Install, first run, look at the output, query it |
| [Presets](https://github.com/danjellesma/curgen/blob/main/docs/presets.md) | Choosing a size or workload |
| [Run and customize a scenario](https://github.com/danjellesma/curgen/blob/main/docs/guides/running-scenarios.md) | Running scenario files, overriding a run, starting from a template |
| [Use the data with your tool](https://github.com/danjellesma/curgen/blob/main/docs/guides/using-the-data.md) | DuckDB, Polars, pyarrow and Athena-style flows |
| [Test anomaly detection](https://github.com/danjellesma/curgen/blob/main/docs/guides/anomaly-detection.md) | Scoring a detector against ground truth |
| [Output, FOCUS and split cost](https://github.com/danjellesma/curgen/blob/main/docs/guides/output-options.md) | Output options and their costs |
| [Simulate a longer period](https://github.com/danjellesma/curgen/blob/main/docs/guides/longer-periods.md) | `--days`, `--start` and row counts |
| [Write your own scenarios](https://github.com/danjellesma/curgen/blob/main/docs/scenarios.md) | Scenario YAML and the shipped scenarios |
| [Output format spec](https://github.com/danjellesma/curgen/blob/main/docs/OUTPUT_FORMAT_SPEC.md) | The output contract |
| [Architecture](https://github.com/danjellesma/curgen/blob/main/docs/architecture.md) | How a run works |
| [CLI reference](https://github.com/danjellesma/curgen/blob/main/docs/reference/cli.md) | Every flag, default and exit code |
| [Generated reference](https://github.com/danjellesma/curgen/blob/main/docs/reference/schema.md) | Schema, actions, selectors and pricing |

## Contributing

See [CONTRIBUTING.md](https://github.com/danjellesma/curgen/blob/main/CONTRIBUTING.md), the
[roadmap](https://github.com/danjellesma/curgen/blob/main/docs/roadmap.md),
[SECURITY.md](https://github.com/danjellesma/curgen/blob/main/SECURITY.md) and the
[Code of Conduct](https://github.com/danjellesma/curgen/blob/main/CODE_OF_CONDUCT.md).

## License and trademarks

Apache-2.0. See [LICENSE](https://github.com/danjellesma/curgen/blob/main/LICENSE).

CURGen is an independent project and is not affiliated with, endorsed by or sponsored by Amazon
Web Services. AWS and the AWS service names used here are trademarks of Amazon.com, Inc. or its
affiliates. Prices come from the public AWS Price List.
