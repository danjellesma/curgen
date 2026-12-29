# Test anomaly detection with ground truth

Ground truth lets you score a detector against a known answer: run it on the CUR, then compare
what it found with what CURGen says happened.

This walkthrough uses a shipped scenario with labelled anomalies and a fixed seed, so you should
get the same numbers shown here:

```bash
curgen run --scenario scenarios/archetypes/saas_startup.yaml
```

Ground truth is on by default. Keep it on while developing detection logic. For your own testing,
the `cost-spike` preset is built for this, but check that `ground_truth/anomalies.json` exists,
because it is only written when the scenario defines anomalies.

## What the answer key contains

**`ground_truth/anomalies.json`** lists the labelled incidents:

```json
{
  "name": "wrong_instance_type",
  "day": 5,
  "hour": 14,
  "sim_hour": 134,
  "description": "Engineer launched r5.2xlarge instead of t3.medium for a web server",
  "severity": "high",
  "expected_detection": {
    "cost_delta_per_hour": 1.008,
    "affected_service": "ec2",
    "affected_team": "engineering"
  }
}
```

This example is from `scenarios/archetypes/saas_startup.yaml`, shortened.

Each entry also carries an `observed` object recording what actually happened in the run:
`status` (`fired`, `not_fired` or `unattributed`), `events_scheduled`, `events_executed`,
`zero_match_events`, `refused_actions`, `first_change_at`, `cost_delta_per_hour` (the measured
list-price change), `ended_at`, `resource_ids`, `product_codes`, `services` and `account_ids`.
The worked example below shows a real one.

**`ground_truth/ground_truth_YYYY-MM-DD.jsonl`** holds a line per event. Two record types matter
most here:

- `hourly_checkpoint` gives the expected total, the change from the previous hour, and
  `demand_variation_cost`, the part of the total that is ordinary demand variation.
- `state_change` gives the cost delta of a single resource transition, with its `resource_id`, and
  carries `cause`. Ordinary demand re-pricing uses `cause: "demand"`, repeats the state, and
  includes a `demand` object with the multiplier, each attribute's baseline and value, and the
  hourly list cost at both.

To avoid scoring traffic noise as an incident, compare against
`total_expected_cost - demand_variation_cost` (the baseline-demand bill), or ignore cost steps
whose `state_change` has `cause: "demand"`.

## Find the cost changes

`curgen query` only registers the CUR and FOCUS views, so read the JSONL with DuckDB directly
(in [UTC](../OUTPUT_FORMAT_SPEC.md#timestamp-formats)):

```sql
SET TimeZone='UTC';

SELECT hour, timestamp, cost_delta_from_previous_hour AS delta, changes_this_hour
FROM read_json_auto('<run_dir>/ground_truth/ground_truth_*.jsonl', union_by_name = true)
WHERE event_type = 'hourly_checkpoint'
  AND ABS(cost_delta_from_previous_hour) > 0.5
ORDER BY hour;
```

On `saas_startup` this returns a row at hour 135 with a delta of `1.008`, which is the
`wrong_instance_type` anomaly above.

## The one-hour offset

That anomaly has `sim_hour` 134, but its cost shows up in the checkpoint at hour 135. A checkpoint
reports the hour that just closed, so an event at hour *H* appears at hour *H+1*. Allow for this
when you match detector output against the checkpoints, or every detection will look an hour late.
`curgen score` uses `observed.first_change_at`, the actual event time, so the checkpoint offset
does not shift its matching window.

## Scoring a detector

`curgen score` compares a findings file with `ground_truth/anomalies.json`:

```bash
curgen score <run_dir> <findings_file> [--window-hours N] [--json] [--min-recall X] [--min-precision X]
```

`--window-hours` sets the detection window in hours after each anomaly starts (default `24`). The
report is a per-anomaly outcome, totals, recall, precision, F1 and mean hours to detect. `--json`
prints the same report as machine-readable JSON with `window_hours`, `anomalies` (`name`,
`status`, `hours_to_detect`) and `totals` (`detected`, `missed`, `not_fired`, `false_positives`,
`duplicates`, `recall`, `precision`, `f1`, `mean_hours_to_detect`). Scoring reports match metrics
only and gives no savings advice. The flag reference is in the [CLI reference](../reference/cli.md#curgen-score).

### Findings file format

The format is chosen by file extension, case-insensitively: `.json` is an array of objects, and
`.csv` has a header row. Each row needs:

- **`timestamp`** (required): an ISO 8601 timestamp. A value with no time zone is treated as UTC.
  A bare date (`YYYY-MM-DD`) means that whole UTC day.
- **`service`** (optional): a CUR product code (`AmazonEC2`) or a CURGen short service name
  (`ec2`, `nat_gateway`), matched case-insensitively.
- **`account_id`** (optional): an AWS account ID.
- **`resource_id`** (optional): an AWS resource ID.

Other fields are ignored. A malformed row names the row (and the field and value) and exits `1`.

```json
[
  {
    "timestamp": "2024-03-06T14:00:00Z",
    "service": "ec2",
    "account_id": "111122223333",
    "resource_id": "i-625d932a7ac00a687"
  },
  {
    "timestamp": "2024-03-01T00:00:00Z",
    "service": "s3"
  }
]
```

```csv
timestamp,service,account_id,resource_id
2024-03-06T14:00:00Z,ec2,111122223333,i-625d932a7ac00a687
2024-03-01T00:00:00Z,s3,,
```

### Matching and scoring rules

- **Eligible anomalies** are `fired` and `unattributed` entries in `anomalies.json`. An anomaly's
  start is the top of the hour of `observed.first_change_at`, so a finding stamped with that hour's
  CUR row counts. It is the declared `sim_hour` (from `manifest.json`'s
  `start_time`) when `first_change_at` is null. `not_fired` anomalies are listed in the report but
  never count as missed and never match a finding.
- **Window**: a timestamp finding matches when it falls in `[start, start + window)` with a
  default window of 24 hours. A date-only finding matches when its UTC day overlaps that window.
- **Optional fields must agree with `observed`**: a supplied `service` must be one of the
  anomaly's observed services/product codes (or, for an `unattributed` anomaly,
  `expected_detection.affected_service`), `account_id` must be in `observed.account_ids`, and
  `resource_id` must be in `observed.resource_ids`. Omitting a field leaves it unconstrained, and so
  does an empty list in `observed`: an `unattributed` anomaly has no recorded account or resource.
- **Several matches**: a finding that fits several anomalies is credited to the one with the most
  recently started window.
- **Duplicates and false positives**: findings are read in time order, whatever the file order. An extra finding matching an anomaly that is already
  detected is a duplicate, not a false positive. A finding that matches no eligible anomaly is a
  false positive.
- **Totals and ratios**: the report gives `detected`, `missed`, `not_fired`, `false_positives`,
  `duplicates`, `recall` (`detected / (detected + missed)`), `precision`
  (`detected / (detected + false_positives)`), `f1` (their harmonic mean) and
  `mean_hours_to_detect` over detected anomalies. A ratio is null when its denominator is zero;
  `f1` is also null when either ratio is null or both are zero, and `mean_hours_to_detect` is null
  when nothing was detected.
- **Exit codes**: `0` on success. `--min-recall` and `--min-precision` accept values from 0 to 1;
  if a threshold is not met, or its ratio is null, the report is still printed and the command
  exits `4`. Missing run directory, missing `anomalies.json`, an old run whose entries have no
  `observed` block, and malformed findings or anomaly input exit `1`. Bad usage or out-of-range
  flags exit `2`.

### Worked example

Run the scenario, and note the run directory it prints:

```bash
curgen run --scenario scenarios/archetypes/saas_startup.yaml
```

Write two findings: one matching `wrong_instance_type` and one unrelated false positive:

```json
[
  {
    "timestamp": "2024-03-06T14:00:00Z",
    "service": "ec2",
    "account_id": "111122223333",
    "resource_id": "i-625d932a7ac00a687"
  },
  {
    "timestamp": "2024-03-01T00:00:00Z",
    "service": "s3"
  }
]
```

Save that as `findings.json`, then score it:

```bash
curgen score <run_dir> findings.json
```

```text
Score report (window 24h)
Anomalies:
  detected  wrong_instance_type  0.0 h
  missed    forgotten_test_rds   n/a
Totals:
  detected: 1
  missed: 1
  not_fired: 0
  false_positives: 1
  duplicates: 0
  recall: 0.50
  precision: 0.50
  f1: 0.50
  mean_hours_to_detect: 0.0 h
```

The matching entry in `ground_truth/anomalies.json` from that run was:

```json
{
  "name": "wrong_instance_type",
  "day": 5,
  "hour": 14,
  "sim_hour": 134,
  "description": "Engineer launched r5.2xlarge instead of t3.medium for a web server",
  "severity": "high",
  "expected_detection": {
    "cost_delta_per_hour": 1.008,
    "explanation": "r5.2xlarge ($0.504/hr) launched instead of t3.medium ($0.0416/hr) - 12x cost increase per instance",
    "affected_service": "ec2",
    "affected_team": "engineering"
  },
  "observed": {
    "status": "fired",
    "events_scheduled": 1,
    "events_executed": 1,
    "zero_match_events": 0,
    "refused_actions": 0,
    "first_change_at": "2024-03-06T14:00:45Z",
    "cost_delta_per_hour": 1.008,
    "ended_at": null,
    "resource_ids": [
      "i-625d932a7ac00a687",
      "i-e96226ed30abe9c0d"
    ],
    "product_codes": [
      "AmazonEC2"
    ],
    "services": [
      "ec2"
    ],
    "account_ids": [
      "111122223333"
    ]
  }
}
```

## Things to watch for

- **`anomalies.json` includes every declared anomaly; check `observed.status`.** `fired` entries
  changed the bill and carry attribution; `not_fired` entries produced no attributed cost change
  and `curgen score` lists them without counting them as missed; `unattributed` entries have no
  resource-level attribution (commitment purchases, exchanges and expiry, or no events). Use `observed` and
  `curgen score` rather than assuming every entry fired.
- **`expected_detection.cost_delta_per_hour` is what the scenario author declared.** The measured
  value is `observed.cost_delta_per_hour` (the list-price sum); the JSONL records are what actually
  happened event by event.
- **`manifest.json` has no per-event costs, by design.** Use `ground_truth/*.jsonl`.
- **Baseline resources have no creation records.** They exist from hour 0, so there is no event to
  attribute them to.
- **Use `--strict` in CI.** A run that silently degraded still exits `0` without it.

For the record formats, see [Ground Truth](../OUTPUT_FORMAT_SPEC.md#2-ground-truth),
[Anomalies (anomalies.json)](../OUTPUT_FORMAT_SPEC.md#anomalies-anomaliesjson) and the
[`curgen score` CLI reference](../reference/cli.md#curgen-score). To write your own incidents, see
[`anomalies`](../scenarios.md#anomalies). The simplest fully worked example is
`scenarios/teaching/cost_change_detection.yaml`: five scripted changes over three days, including
a tag change that costs nothing, so a good detector should ignore it.
