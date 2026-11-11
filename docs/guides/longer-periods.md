# Simulate a longer period

Each preset has a default length. Use `--days` to change it, and `--start` to choose when it
begins:

```bash
curgen run --preset startup --days 90 --start 2026-01-01
```

## What changes

**You get one CUR file per calendar month.** A run that crosses a month boundary writes one
`BILLING_PERIOD=YYYY-MM` directory per month, like an AWS export. `curgen query` still shows them
as the single `cur2` view.

**Output and run time grow with the period.** Rows scale with resources × hours, so doubling the
days roughly doubles the rows. Try a short run first. The summary at the end of a run shows the
time and output size, which you can scale up to estimate a longer one.

**Patterns and random churn extend with the run.** Business-hours patterns and stochastic churn
are worked out for the full period, so a 90-day run keeps its weekly rhythm throughout.

## What doesn't change

**Scripted events stay at the hours they were written for.** A longer run doesn't repeat them. If
a preset has one incident in its default period, a 90-day run still has one incident, followed by
quiet time.

**Shortening a run can remove events.** Anything scheduled after the new end is dropped, including
anomalies. CURGen tells you when this happens. If an anomaly you expected is missing from
`anomalies.json`, this is the likely reason.

For repeating incidents across a long period, write a scenario with
[`stochastic_events`](../scenarios.md#stochastic_events) or
[`patterns`](../scenarios.md#patterns).

## Reduce row counts

With a scenario, you can roll older usage up to daily rows:

```bash
curgen run --scenario my_scenario.yaml --fidelity aggregated
```

This keeps hourly rows only for the most recent days. It writes both daily and hourly rows into one
file, which real AWS exports don't do, so read
[Daily aggregation](../OUTPUT_FORMAT_SPEC.md#daily-aggregation) before relying on it.
