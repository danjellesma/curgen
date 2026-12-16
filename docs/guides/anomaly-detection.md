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

`curgen query` only registers the CUR and FOCUS views, so read the JSONL with DuckDB directly:

```sql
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
when you match detector output against the answer key, or every detection will look an hour late.

## Scoring a detector

A simple loop for CI:

1. Generate a run with a fixed `--seed`.
2. Run your detector on `cur2/`.
3. For each entry in `anomalies.json`, check that you flagged the right service within a small
   window after `sim_hour`.
4. Count anything else you flagged as a false positive, using the checkpoints to see whether a
   real change happened then.

## Things to watch for

- **`anomalies.json` lists anomalies whether or not they fired.** Confirm against the checkpoints
  or `state_change` records.
- **`cost_delta_per_hour` is what the scenario author declared.** The JSONL records are what
  actually happened.
- **`manifest.json` has no per-event costs, by design.** Use `ground_truth/*.jsonl`.
- **Baseline resources have no creation records.** They exist from hour 0, so there is no event to
  attribute them to.
- **Use `--strict` in CI.** A run that silently degraded still exits `0` without it.

For the record formats, see [Ground Truth](../OUTPUT_FORMAT_SPEC.md#2-ground-truth) in the output
spec. To write your own incidents, see [`anomalies`](../scenarios.md#anomalies). The simplest
fully worked example is `scenarios/teaching/cost_change_detection.yaml`: five scripted changes over
three days, including a tag change that costs nothing, so a good detector should ignore it.
