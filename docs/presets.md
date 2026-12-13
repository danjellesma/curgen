# Presets

A preset is a ready-made scenario you run by name. Use one unless you need something specific,
in which case see [Run and customize a scenario](guides/running-scenarios.md).

```bash
curgen presets           # list them
curgen presets --json    # the same, for scripts
curgen run --preset startup
```

## Choosing one

Decide which question you're asking:

- **"I need a bill of a certain size."** Use a size preset.
- **"I need a bill shaped like a particular kind of system."** Use a workload preset.

## Size presets

These go from smallest to largest. Pick by how much data you want your tool to handle.

`solo`, `startup`, `small`, `medium`, `large`, `enterprise`

## Workload presets

These are built around one kind of system or behaviour rather than around scale.

| Preset | Use it when |
|---|---|
| `serverless` | Your tool needs to handle a serverless cost profile |
| `kubernetes` | Your tool looks at container and cluster spend |
| `data-platform` | Your tool looks at analytics and data-store spend |
| `cost-spike` | You are testing detection of sudden cost changes |
| `ai-app` | Your tool looks at foundation model inference and Bedrock spend |

## All presets at a glance

The [preset table](reference/presets.md) lists each one with its measured monthly spend and
resource count. `curgen presets` prints the same data.

## What size am I?

1. Find your monthly AWS bill, or the bill of the kind of customer you're building for.
2. Find the closest monthly spend in the [preset table](reference/presets.md).
3. If you land between two presets, take the smaller one. It runs faster, and you can move up
   once your pipeline works.

You don't have to match exactly. For testing a dashboard or a detector, the shape of the data
usually matters more than the total. Move up a size when the thing you're testing is how your
tool copes with volume.

## Options that change a run

```bash
curgen run --preset medium --days 90 --start 2026-01-01 --seed 7 --output ./data
```

Use `--days` and `--start` when the period matters, as described in
[Simulate a longer period](guides/longer-periods.md). Set `--seed` when you want a different run
that is still reproducible. To change what gets written, see
[Output, FOCUS and split cost](guides/output-options.md). The [CLI reference](reference/cli.md) has
every flag.
