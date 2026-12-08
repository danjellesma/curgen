# Roadmap

Nothing here is scheduled. CURGen has one maintainer, so work is ordered by what makes the output
more trustworthy and more useful rather than by a calendar.

Recently finished:

- **FOCUS at scale.** FOCUS output now streams into calendar-month partitions
  (`focus/data/BILLING_PERIOD=...` plus a per-month manifest), the same windowed rendering CUR 2.0
  uses, so peak memory stays flat as a run grows.

Roughly in order:

1. **`curgen score`.** Grade a cost-anomaly detector's findings against the answer key
   (`ground_truth/anomalies.json`), so CURGen works as a benchmark and not only as a data source.
2. **Non-usage line items.** Tax, credits, refunds and fees as scenario-declared charges, which
   also unlocks more of the FOCUS specification.
3. **Pricing tier fixes.** API Gateway and CloudFront tiers, S3 data transfer, and KMS
   AWS-managed key fees.
4. **A supported Python API.** Public exports and a documented way to run a simulation from
   code. Until then, the CLI and the [output format](OUTPUT_FORMAT_SPEC.md) are the supported
   interface.
5. **EC2 depth.** Operating systems, tenancy and Spot.
6. **Scenario sections that are parsed but not yet used.** `growth_curve`, `tech_mix` and
   `tagging_policy`, which would enable seasonal and ramp-up scenarios.
7. **Savings Plans and Reserved Instances**, building on non-usage line items.

If something on the [Limitations](limitations.md) page is blocking you, say so in an issue. Real
needs help decide what comes next.
