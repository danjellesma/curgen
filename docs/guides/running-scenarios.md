# Run and customize a scenario

Presets cover common cases. When you need a particular estate, incident or calendar, run a
scenario file instead. This page shows how to run one, how to change a run without editing the
file, and how to start your own from a template. For every key a scenario accepts, see
[Write your own scenarios](../scenarios.md).

## Run a scenario file

Any scenario in `scenarios/` runs the same way as a preset, with `--scenario` instead of
`--preset`:

```bash
curgen run --scenario scenarios/teaching/simple_lifecycle.yaml
```

```
CURGen v0.10.0  Simple Lifecycle
  Period       2024-01-01 to 2024-01-08 (7 days)
  Estate       1 account, 1 region
  Seed         42
  Output       output/simple_lifecycle_20261209T031746Z

Done in 0.2s  (setup 0.0s, simulate 0.0s, write 0.1s)
  Resources    10
  CUR rows     1,430  (104.4 KB on disk)
  Spend        $14.87 total, about $64.62/month
  Top services AmazonEC2 $14.87 (100%)
  Output       output/simple_lifecycle_20261209T031746Z
```

Some shipped scenarios worth running, depending on what you are building:

| You are testing | Run |
|---|---|
| A cost dashboard or report | `scenarios/archetypes/saas_startup.yaml` |
| An anomaly detector | `scenarios/teaching/cost_change_detection.yaml`, then `scenarios/archetypes/mid_size_saas.yaml` |
| Cost attribution for spend with no creation event | `scenarios/teaching/baseline_example.yaml` |
| Multi-account or payer/member billing | `scenarios/teaching/consolidated_billing.yaml` |
| Regional price differences | `scenarios/teaching/multi_region.yaml` |
| Spend that moves between services | `scenarios/teaching/attribution_shift.yaml` |

The [shipped scenarios table](../scenarios.md#shipped-scenarios) lists the rest.

## Change a run without editing the file

The `run` flags apply to scenario files as well as presets. Each one overrides the matching value
in the YAML for that run only.

Simulate a different month, for longer, with different random choices:

```bash
curgen run --scenario scenarios/archetypes/saas_startup.yaml \
    --start 2026-01-01 --days 30 --seed 7
```

Write the bill only, as fast as possible, into a directory of your choice:

```bash
curgen run --scenario scenarios/archetypes/mid_size_saas.yaml \
    --no-ground-truth --output ./fixtures
```

Also write FOCUS output next to the CUR:

```bash
curgen run --scenario scenarios/teaching/multi_account_simple.yaml --focus
```

Shortening a run drops whatever was scheduled after the new end, and the run says so:

```
$ curgen run --scenario scenarios/teaching/simple_lifecycle.yaml --days 3
  ...
  Note: --days 3 dropped 1 scripted event(s) and 0 anomaly(ies) scheduled past the new end
```

Here the instances that would have been terminated on day 6 run to the end of the shorter
period instead. [Simulate a longer period](longer-periods.md) covers what `--days` does and does
not change. The [CLI reference](../reference/cli.md) has every flag.

### Same scenario, several seeds

The seed decides resource IDs and every random choice: stochastic churn, which resources a
selector picks, generated names. Two seeds give two different bills from one scenario, and each
one is reproducible:

```bash
for seed in 1 2 3; do
    curgen run --scenario scenarios/teaching/stochastic_ec2.yaml \
        --seed "$seed" --output "./runs/seed-$seed"
done
```

Scripted events still happen at the hours written in the file, so only the random parts differ.

## Use it in a script or CI

With `-q`, the run prints only the run directory on stdout, so you can capture it:

```bash
RUN=$(curgen run --scenario my_scenario.yaml --strict -q)
curgen query "$RUN" "SELECT COUNT(*) FROM cur2"
```

Always add `--strict` when a script or a test depends on the result. Without it, a scripted
event that matched no resources still exits `0`. With it, the run exits `3`, after writing the
output:

```
$ curgen run --scenario my_scenario.yaml --strict -q
Error: --strict: run completed with diagnostics (1 zero-match events, 0 refused actions, 0 pricing fallbacks); see warnings above and manifest.json
```

`manifest.json` in the run directory says which event it was:

```json
"diagnostics": {
  "zero_match_events": [
    {"hour": 144, "action": "terminate_instances", "selector": "instance_type=t3.large"}
  ],
  "refused_actions": [],
  "pricing_fallbacks": []
}
```

## Start from a template

Templates are scenarios meant to be copied and edited. Each one starts with a comment saying what
it models and which keys are worth changing first. `curgen new` lists them:

```
$ curgen new
Scenario templates
  blank            The minimum valid scenario, with every optional section ready to uncomment
  steady_estate    An inherited estate across several services, with waste, and little change over time
  anomaly_testbed  A quiet estate with labelled incidents of different shapes, for scoring a detector
  ...
```

The [templates reference](../reference/templates.md) has the full list. Give a template name, and
optionally a path, to get your own copy:

```
$ curgen new anomaly_testbed my_scenario.yaml
Wrote my_scenario.yaml from template 'anomaly_testbed'. Edit it, then:
  curgen run --scenario my_scenario.yaml --dry-run  check that it loads
  curgen run --scenario my_scenario.yaml --strict   run it
```

`curgen new` works from an installed wheel as well as from a checkout, and never overwrites a
file unless you pass `--force`.

`--dry-run` catches load errors: unknown keys and actions, events out of order or past the end,
bad account IDs. `--strict` catches what only a run can find: an event that changed nothing.
Use both every time you edit.

## Common changes

These snippets show the edits people make most often. Each goes into an existing scenario.

### Make the estate bigger or smaller

Change `count` on baseline resources and launch events. Cost scales with it:

```yaml
baseline:
  resources:
    - service: ec2
      count: 40              # was 8
      instance_type: t3.medium
      tags: {team: engineering, env: prod}
```

If a later event terminates or modifies these resources by `count`, change that `count` too.

### Rename the company and move the dates

```yaml
company: "Acme Analytics"
simulation:
  start_date: "2026-01-01T00:00:00"
  duration_hours: 720        # 30 days
```

Every scripted event hour is counted from `start_date`, so moving the start moves the whole
timeline with it. Extending `duration_hours` adds quiet time at the end. It does not repeat
events.

### Add a team

Give the new team's resources their own tag, so a tag-based report can separate them:

```yaml
scripted_events:
  - hour: 48
    action: create_rds_instances
    count: 2
    db_instance_class: db.r5.large
    engine: postgres
    tags: {team: ml, env: prod}
```

Events must stay in hour order, so put this between the events either side of hour 48.

### Add a labelled incident

An entry under `anomalies` runs its events at `day * 24 + hour` and records the incident in
`ground_truth/anomalies.json`:

```yaml
anomalies:
  - name: oversized_batch_fleet
    day: 3
    hour: 2
    description: "Batch fleet launched on m5.4xlarge instead of m5.large"
    severity: high
    events:
      - action: launch_instances
        count: 6
        instance_type: m5.4xlarge
        tags: {team: data, workload: batch}
    expected_detection:
      cost_delta_per_hour: 4.608     # measured from ground truth, see below
      explanation: "6 x m5.4xlarge where m5.large was intended"
      affected_service: ec2
      affected_team: data
```

`expected_detection` is optional, but if you include it, `cost_delta_per_hour` and `explanation`
are required. Nothing checks the number against the run, so measure it rather than estimate it:
run the scenario, then read the `hourly_checkpoint` for the hour after the incident.
[Test anomaly detection](anomaly-detection.md) shows the query. In this example the incident is
at hour 74 (`3 * 24 + 2`), and the checkpoint at hour 75 shows `4.608`.

### Tear down exactly what you created

`count` takes the lowest IDs among everything the selector matches, which can include resources
from the baseline or from random churn. Tag what an event creates, and select on that tag when
you remove it:

```yaml
  - hour: 10
    action: launch_instances
    count: 6
    instance_type: c5.xlarge
    tags: {workload: load-test}

  - hour: 14
    action: terminate_instances
    count: 6
    selector: "tag:workload=load-test"
```

[Selectors](../reference/selectors.md) lists every key you can select on.

## Check that a change landed

Look at the hours around an event in the CUR. In `simple_lifecycle.yaml` the ten instances are
terminated at hour 144, which is 2024-01-07 00:00:

```bash
curgen query "$RUN" \
    "SELECT line_item_usage_start_date AS hour,
            COUNT(DISTINCT line_item_resource_id) AS instances,
            ROUND(SUM(line_item_unblended_cost), 4) AS cost
     FROM cur2
     WHERE line_item_usage_start_date >= '2024-01-06 22:00'
     GROUP BY 1 ORDER BY 1"
```

```
│ 2024-01-06 22:00:00+00 │ 10 │ 0.104 │
│ 2024-01-06 23:00:00+00 │ 10 │ 0.104 │
```

There are no rows from hour 144 onwards, because nothing is running. The ground truth shows the
same change per resource. `curgen query` can read it with DuckDB's `read_json_auto`:

```bash
curgen query "$RUN" \
    "SELECT timestamp, resource_id, cost_delta
     FROM read_json_auto('$RUN/ground_truth/*.jsonl', union_by_name = true)
     WHERE event_type = 'state_change' AND timestamp >= '2024-01-07'"
```

If an event you wrote doesn't show up, check these in order:

1. `diagnostics` in `manifest.json`, for events that matched nothing or were refused. The run
   summary adds a `Scripted events` line when there are any.
2. Warnings on stderr. A pattern whose schedule doesn't parse loads with a warning and creates no
   events.
3. Keys under `baseline:`. A misspelled key there is ignored without an error.
4. A `--days` override that dropped the event.

[Write your own scenarios](../scenarios.md) explains each of these in detail.
