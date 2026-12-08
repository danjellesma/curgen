# Roadmap

Nothing here is scheduled. CURGen has one maintainer, so work is ordered by what makes the output
more trustworthy and more useful rather than by a calendar.

Recently finished:

- **FOCUS at scale.** FOCUS output now streams into calendar-month partitions
  (`focus/data/BILLING_PERIOD=...` plus a per-month manifest), the same windowed rendering CUR 2.0
  uses, so peak memory stays flat as a run grows.
- **Reserved Instances and Savings Plans.** EC2, RDS, ElastiCache, OpenSearch and Redshift RIs plus
  Compute and EC2 Instance Savings Plans, with AWS's purchase precedence, payer sharing and
  amortization in CUR 2.0 and FOCUS.
- **Non-`Usage` line items.** Fee, `RIFee`, `DiscountedUsage`, `SavingsPlanNegation` and the Savings
  Plan upfront/recurring fee rows are rendered.
- **EC2 platform depth.** Operating system and tenancy attributes flow into pricing and CUR 2.0
  billing codes.
- **Python 3.12 support.** The minimum Python is now 3.12, down from 3.14. Python 3.11 stays
  unsupported because the golden files encode 3.12's compensated `sum()`.

Roughly in order:

1. **`curgen score`.** Grade a cost-anomaly detector's findings against the answer key
   (`ground_truth/anomalies.json`), so CURGen works as a benchmark and not only as a data source.
2. **Pricing tier fixes.** API Gateway and CloudFront tiers, S3 data transfer, and KMS
   AWS-managed key fees.
3. **A supported Python API.** Public exports and a documented way to run a simulation from
   code. Until then, the CLI and the [output format](OUTPUT_FORMAT_SPEC.md) are the supported
   interface.
4. **EC2 Spot.** Spot instances and their interruption behaviour.
5. **Scenario sections that are parsed but not yet used.** `growth_curve`, `tech_mix` and
   `tagging_policy`, which would enable seasonal and ramp-up scenarios.

If something on the [Limitations](limitations.md) page is blocking you, say so in an issue. Real
needs help decide what comes next.
