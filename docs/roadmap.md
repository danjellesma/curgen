# Roadmap

Nothing here is scheduled. CURGen has one maintainer, so work is ordered by what makes the output
more trustworthy and more useful rather than by a calendar.

Recently finished, in 0.10.0:

- **CUR 2.0 values spelled the way AWS spells them.** Usage types, operations, units, the `product`
  map and line item IDs. The
  [changelog](https://github.com/danjellesma/curgen/blob/main/CHANGELOG.md) has a migration table.
- **A business day by default.** Usage follows [New York office hours](scenarios.md#demand) unless a
  scenario turns that off.
- **Monthly volume tiers.** API Gateway, CloudFront and S3 transfer are billed at the tier the month
  has reached, counted across every account.
- **FOCUS totals that match CUR 2.0** for AWS Support fees and Spot list prices.

Earlier, in 0.9.0:

- **Bills corrected against AWS's rules.** Stopped RDS instances, bare metal reservations, EKS and
  ECS scaling, and usage settings that were accepted but never billed. The
  [changelog](https://github.com/danjellesma/curgen/blob/main/CHANGELOG.md) lists every case.
- **Inter-region data transfer.** Scenarios can declare
  [flows between two regions](scenarios.md#inter-region-data-transfer), billed at AWS's rate for
  the pair.
- **Daily CUR 2.0.** `--cur-granularity daily` writes the whole export with
  [one row per UTC day](OUTPUT_FORMAT_SPEC.md#uniform-daily-output).
- **More complete FOCUS.** Split cost allocation for containers, and Bedrock tokens billed as
  FOCUS 1.5 AI rows.
- **Extended Support ground truth**, per resource and billing period.

Earlier, in 0.8.0:

- **Detector scoring.** `curgen score` [grades an anomaly detector](guides/anomaly-detection.md#scoring-a-detector)
  against what each scripted anomaly really did, and can fail a CI build below a threshold.
- **Contract ground truth.** [`contract_truth.json`](OUTPUT_FORMAT_SPEC.md#contract-truth-contract_truthjson)
  records the contract terms, each billing period's invoice total, and commitment utilization and
  coverage.
- **EC2 Spot instances.** Scenarios declare their own [Spot discount](scenarios.md#spot), with
  daily price variation and interruptions.

Earlier, in 0.7.0:

- **Messy tags with an answer key.** A [`tagging_policy`](scenarios.md#tagging_policy) leaves
  resources untagged, drops or misspells keys and activates them late, while
  `ground_truth/tag_truth.json` records the true allocation.
- **Restated bills.** CUR 2.0 can [replay an open billing period](scenarios.md#output) as the
  series of deliveries AWS would send.
- **Audited pricing.** Every bundled price file records where it came from, and an import stops on
  any large or missing price.

Earlier, in 0.6.0:

- **The contract side of the bill.** Scenarios can declare
  [EDP and private-pricing discounts](scenarios.md#discount), [credits](scenarios.md#credits),
  [refunds](scenarios.md#refunds) and [tax](scenarios.md#tax),
  [AWS Support plan fees](scenarios.md#support) and
  [Marketplace subscriptions](scenarios.md#marketplace_subscriptions).
- **More of what real bills charge for.** RDS and EKS extended support,
  [inter-AZ data transfer](scenarios.md#inter-az-data-transfer) and opt-in split cost
  allocation for EKS pods and ECS tasks.
- **Realistic demand.** Non-EC2 usage follows a [demand curve](scenarios.md#demand) by default,
  with a time-zone-aware business-hours cadence (America/New_York 09:00-18:00 by default), yearly
  seasonality, a growth trend and month-end peaks. Ground truth separates that normal variation
  from real changes.
- **FOCUS 1.5**, now the default, with 1.4 still selectable, and opt-in daily FOCUS rows.
- **Scenario templates** with `curgen new`, and a guide to running and customizing scenarios.
- **Faster long runs.** Rendering runs on worker threads and billing periods are written
  concurrently, so a year-long `medium` run takes about half the time it did.

Earlier, in 0.5.0: Reserved Instances and Savings Plans end to end, the full set of commitment
line items, FOCUS in monthly partitions, EC2 operating system and tenancy pricing, and Python 3.12
support.

Roughly in order:

1. **A supported Python API.** Public exports and a documented way to run a simulation from
   code. Until then, the CLI and the [output format](OUTPUT_FORMAT_SPEC.md) are the supported
   interface.
2. **Scenario sections that are parsed but not yet used.** `growth_curve` and `tech_mix`.
   Seasonality and steady growth already come from the
   [`demand`](scenarios.md#demand) block; `growth_curve` would add growth in the
   number of resources (linear, exponential or a migration spike), and `tech_mix` would set the
   service mix.

EC2 Spot instances are modelled; Spot-managed EKS node groups and ECS capacity are the remaining
Spot gap.

If something on the [Limitations](limitations.md) page is blocking you, say so in an issue. Real
needs help decide what comes next.
