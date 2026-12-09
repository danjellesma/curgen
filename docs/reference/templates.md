<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Scenario templates

Starting points for your own scenario. `curgen new TEMPLATE [PATH]` copies one for you to edit; each file begins with a comment saying what it models and which keys to change first. Every template runs cleanly under `--strict`, checked by `tests/test_templates.py`.

| Template | File | Start here when you want |
|---|---|---|
| `blank` | `scenarios/templates/blank.yaml` | The minimum valid scenario, with every optional section ready to uncomment |
| `steady_estate` | `scenarios/templates/steady_estate.yaml` | An inherited estate across several services, with waste, and little change over time |
| `anomaly_testbed` | `scenarios/templates/anomaly_testbed.yaml` | A quiet estate with labelled incidents of different shapes, for scoring a detector |
| `business_hours` | `scenarios/templates/business_hours.yaml` | Weekday scale-up and scale-down plus a nightly batch job |
| `organization` | `scenarios/templates/organization.yaml` | A payer account with member accounts, each in its own region |
| `churn` | `scenarios/templates/churn.yaml` | Seeded random launches and deletions on top of a small estate |
| `rightsizing` | `scenarios/templates/rightsizing.yaml` | Oversized resources followed by a downsizing, for tracking savings |
