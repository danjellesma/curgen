# Glossary

Terms CURGen uses precisely, in the sense the code uses them. For how the pieces fit together see
[architecture.md](architecture.md); for the output contract see
[OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md); for authoring scenarios see [scenarios.md](scenarios.md).

Terms marked ⚠️ are accepted by the schema but not fully wired up — see [Known gaps](#known-gaps).

---

## Output artifacts — what a run produces

### CUR (Cost and Usage Report)
The AWS billing export format. CURGen emits **CUR 2.0** only. Line-item oriented: every row is one
dimension of one charge for one hour of one resource.

### CUR 2.0
The current AWS CUR schema. The columns are pinned in alphabetical order in
`schemas/cur2_columns.json`; for which columns are `in_scope`, nullable and populated, see
[`reference/schema.md`](reference/schema.md). Output lands at
`cur2/data/BILLING_PERIOD=YYYY-MM/`, one file per calendar month (see
[OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md#billing-periods)). Timestamps are Parquet `INT64`
microseconds without a timezone annotation, holding the UTC wall-clock value. Non-nullable numbers
are `0.0` where they do not apply and the five non-nullable reservation strings are `""`; every
other string writes blank as null; every map column is an empty map rather than null when it has
nothing to say. Columns outside `in_scope` are present in the file but may be null, and some
in-scope columns are not yet populated.

### FOCUS
FinOps Cost and Reporting Specification — a vendor-neutral, emerging alternative to CUR. CURGen's
FOCUS output is opt-in; the [schema reference](reference/schema.md) shows which columns it
populates. Three spec versions are supported: 1.2, in the shape of AWS's own export table, 1.4, and
1.5, the default. `FocusObserver` renders one or more selected versions when you
pass `curgen run --focus` (or set `output.focus_enabled`), into monthly partitions under `focus/`;
`--focus-version` (repeatable) or `output.focus_versions` selects others. Rows are hourly by
default; `--focus-granularity daily` or `output.focus_granularity: daily` rolls each one-hour
charge period up to its UTC day. `ServiceName` follows the AWS product code, so every row billed
under `AmazonEC2` — EBS, NAT Gateway and EKS node-group rows included — is `Amazon Elastic Compute
Cloud`. `curgen query` then exposes a `focus` view onto the highest version present, plus
a versioned view such as `focus_v1_5` for each file that exists.

### Ground truth / answer key
The **expected-cost record** of a run: for every resource transition, what it cost and why, and for
every hour, the total the bill *should* show. Written as JSONL to `ground_truth/ground_truth_<date>.jsonl`.

It is the reference your tooling is graded against. See [Ground truth in depth](#ground-truth-in-depth).

### Manifest
`manifest.json` — run metadata: scenario path, seed, version, time bounds, resource and event counts,
and a `diagnostics` block listing every silent degradation the run hit. Written by the director, not an
observer. `expected_cost_changes[]` lists each scripted event's `hour` and `action` only; per-event
costs live in `ground_truth/*.jsonl` (`expected_delta_source` points there). The per-period CUR 2.0
and FOCUS manifests under `cur2/metadata/` and `focus/metadata/` are separate files; the CUR 2.0
manifest's `dataFiles` are full `s3://curgen-example-bucket/curgen-cur2/...` URIs whose part after
`curgen-cur2/` is the path under the run's `cur2/` directory.

### Diagnostics
The three ways a run can quietly do the wrong thing, all surfaced in `manifest.json` and the CLI summary:

| Diagnostic | Meaning |
|---|---|
| `zero_match_events` | A scripted event's selector matched no resources, so it did nothing |
| `refused_actions` | A selected resource that the action declined to change — wrong type, wrong state, or e.g. a capacity update on a `PAY_PER_REQUEST` table. One entry per resource, with its `resource_type` and `state` |
| `pricing_fallbacks` | A price lookup missed and fell back to a flat default |

All three are why `curgen run --strict` exists: it exits **3** if any list is non-empty, after still
writing output. Detection only — no prices or behaviour change.

---

## Core concepts — how cost is actually computed

### Resource
A simulated piece of infrastructure: `EC2Resource`, `RDSResource`, `S3BucketResource`, and so on for
25 services. Each lives in `models.py` and carries its own state, attributes, account, region and tags.

### Resource state
Where a resource is in its lifecycle (`PENDING`, `RUNNING`, `STOPPING`, `STOPPED`, `DELETING`, …).
Not every service uses every state.

### Billable / `is_billable()`
The single predicate deciding whether a resource is currently accruing cost.
`billing_interval.is_billable()` is the only authority — it is deliberately *not* a base-state check
on `RUNNING`/`ACTIVE`, because some services carry a sub-state that leaves the billable range while
the base state stays put (a disabled CloudFront distribution never leaves `DEPLOYED` at the
`resource.state` level). Ground truth shares this exact predicate so the answer key cannot drift
from the bill.

### Billing key
A hashable tuple identifying *what is being billed* — service, resource id, region, and the
service-specific priced attributes. `extract_billing_key(resource)` produces it. Two mutations with the
same billing key are the same charge and must share one interval.

### Billing interval
A span of simulation time over which a resource's billing key is **constant**. One interval = one
stable configuration, priced once, expanded to many hourly rows later. Created by a mutation, closed
by the next mutation of that resource, or by end-of-simulation.

### Interval ledger
`billing_interval.IntervalLedger` — the ordered record of every closed and currently-open interval.
This is the actual source of truth for CUR rows. It snapshots the *billing key*, not a live resource
reference, so later mutations cannot retroactively rewrite recorded history.

### Chokepoint
`_record_billing_change()` in `director/core.py`. Every priced mutation in every service mixin routes
through it, and its only consumer is the interval ledger. If you add a priced attribute, this is the
function that must hear about it.

### Line item
One billable dimension from `pricing.price_<svc>()`: a `usage_type`, `operation`, `unit`, `quantity`
and `rate`. Pricing returns these decomposed rather than a single blended hourly float.

### Decomposed line items
One resource-hour emitting **several rows**, one per line item. An RDS instance-hour is four rows
(instance, storage, IOPS, backup); DynamoDB is three (RCU, WCU, storage). Same total cost, more rows —
which matters when sizing datasets.

### Observer
An object notified of simulation events, responsible for rendering output. Three exist:
`CUR2Observer`, `GroundTruthObserver`, `FocusObserver`.

Critically, `CUR2Observer` **ignores the notifications entirely** — its `on_state_change`,
`on_hour_boundary` and `on_tag_change` are all no-ops. It reads the interval ledger once at
`finalize()`. Ground truth is the opposite: it reacts per event.

---

## Commitments — Reserved Instances and Savings Plans

### Reserved Instance (RI)
A reservation of EC2 capacity at a discounted rate for a 1- or 3-year term, paid All, Partial or No
Upfront. A **regional** RI is size-flexible within an instance family; a **zonal** RI covers only
the exact instance type in one Availability Zone. Covered usage renders as `DiscountedUsage`; the
one-time purchase fee is `Fee` (a `Purchase` on its own invoice, spanning the term), and `RIFee`
carries the monthly amortized and unused amounts. A **Standard** RI is fixed for its term; a
**Convertible** RI can be exchanged.

### Convertible RI exchange
Swapping one or more convertible RIs for a different configuration of equal or higher value. Value is
what is left: the unamortized upfront fee plus the hourly fees still due. The new RI keeps the old end
date, and its count is rounded up to cover the value given up. If it carries more upfront value, the
difference is a one-time **true-up**.

### DynamoDB reserved capacity
Read or write capacity units reserved for a region in blocks of 100, for an upfront fee plus an hourly
fee. It bills like a Reserved Instance but is measured in capacity units, so it has no normalization
factor.

### EBS snapshot
A copy of an EBS volume, billed for the data it stores. The first is full and later ones store only
what changed. It does not depend on its volume: one whose volume was deleted keeps billing, and is
called orphaned. The archive tier stores a full copy at a lower rate, with a charge for retrieval and
a 90-day minimum.

### Capacity reservation (ODCR)
An EC2 On-Demand Capacity Reservation holds capacity for an instance type in one Availability Zone. It
is not a discount: capacity in use bills as the instance's own `BoxUsage`, and capacity nobody uses
bills as `UnusedBox` at the same On-Demand rate. Regional RIs and Savings Plans can cover both.

### Savings Plan (SP)
A commitment to spend a fixed hourly amount on eligible compute for a term, in exchange for a
discounted rate. A **Compute** SP covers EC2, ECS Fargate and Lambda broadly; an **EC2 Instance** SP
is narrowed to one region and one instance family. Covered usage emits one `SavingsPlanCoveredUsage`
row per resource, offset by `SavingsPlanNegation` rows aggregated per account and SKU, while `SavingsPlanRecurringFee` and `SavingsPlanUpfrontFee`
carry the plan's own cost. Savings Plan fee rows use AWS's usage-type spelling (`ComputeSP:...`
or `USE2-EC2SP:...`) and a quantity of one, so the rate equals the cost on each row.

### Amortized cost / Effective cost
The commitment's true hourly cost: the upfront fee spread evenly across the term's hours plus the
recurring charge. CUR 2.0 reports it in the effective-cost columns (for example
`reservation_effective_cost` and `savings_plan_savings_plan_effective_cost`), while the unblended
(cash) columns show what was actually invoiced that hour. The difference is why a covered hour can
bill `$0` cash and still carry cost.

### Normalization factor
The weight AWS gives an instance size when matching size-flexible regional RIs. Units are relative
to the family's smallest size, so an `m5.xlarge` consumes twice the units of an `m5.large`. A
regional RI has a fixed number of units to spend each hour, and coverage depends on how those fit
the running estate, not on instance counts.

### Commitment utilization
How much of what was reserved or committed was actually used: used normalized units as a share of
reserved units for RIs, or spent commitment as a share of the hourly commitment for SPs. Low
utilization means you paid for capacity or budget that ran idle.

### Commitment coverage
The share of eligible on-demand cost that commitments paid for. Coverage is about the estate — how
much of the bill a commitment covered — while utilization is about the commitment itself. You can
have full utilization and low coverage at once: every reserved unit is working, but most usage is
still on-demand.

Ground-truth `hourly_checkpoint` records expose both per program in `ri_utilization_pct`,
`sp_utilization_pct`, `ri_coverage_pct` and `sp_coverage_pct`; the
[output spec](OUTPUT_FORMAT_SPEC.md) defines the fields.

### AWS Marketplace / billing entity
Third-party software bought through AWS. It appears on the same bill but under a different
`bill_billing_entity` (`AWS Marketplace` rather than `AWS`), with the seller as seller of record in
`line_item_legal_entity`. Commitments never apply to it, and neither do AWS discounts unless the
scenario opts Marketplace into its [`discount`](scenarios.md#discount), so Marketplace spend is the usual
exclusion when measuring commitment coverage. A scenario declares subscriptions under
`marketplace_subscriptions` ([Scenarios](scenarios.md#marketplace_subscriptions)).

### Discount / EDP
An Enterprise Discount Program agreement, or a privately negotiated rate: a scenario-level
percentage off every service's public on-demand rate, with per-service overrides and an opt-in for
Marketplace. CUR 2.0 keeps the gross `line_item_unblended_cost` and adds a matching negative
`EdpDiscount`/`PrivateRateDiscount` row, so gross minus the discount is net; without a declared
discount the `line_item_net_*`, `reservation_net_*` and `savings_plan_net_*` columns are null.
FOCUS bills the reduced price inside the charge, with `ListCost` left at the public price. Declared under `discount:`
([Scenarios](scenarios.md#discount)), and [Discounts](OUTPUT_FORMAT_SPEC.md#discounts) has the
column detail.

### Credit, refund and tax
The three billing adjustments CURGen can declare. A **credit** is a USD balance applied to eligible
AWS usage and recurring-fee charges (never upfront fees or Marketplace), applied day by day,
soonest-expiring first, with the balance carried across billing periods. A **refund** is a one-off
negative charge on an account and product code. **Tax** is a rate on a period's net charges per
account, product code and billing entity, after credits and refunds. Both bases are the charge after
a declared [`discount`](scenarios.md#discount). They render as CUR 2.0 `Credit`/`Refund`/`Tax` line items,
FOCUS `Credit`/`Adjustment`/`Tax` rows and ground-truth `billing_adjustment` records. See
[Scenarios](scenarios.md#credits) and the
[output spec](OUTPUT_FORMAT_SPEC.md#credit-refund-and-tax-line-items).

### AWS Support plan
A monthly plan fee AWS charges for support, rather than a usage charge. A scenario declares one under
`support:` ([Scenarios](scenarios.md#support)): `developer`, `business`, `enterprise_on_ramp` or
`enterprise`. The fee is the greater of the plan's monthly minimum ($29, $100, $5,500 or $15,000) and
the marginal tier rate applied to the period's **gross** AWS charges, so it is computed before any
[`discount`](scenarios.md#discount) or credit, and a declared discount nets the rendered support line
without moving the tier the fee lands in. Developer and Business are billed per account on that
account's own spend, while the two Enterprise plans aggregate every account under the same payer. The
fee is monthly and not prorated, so a partial month pays a whole month's plan fee. CUR 2.0 gains one
`Usage` row per billing period, FOCUS one `Usage` row per billing period with the same fee, and
ground truth a `support_charge` record. See
[AWS Support line items](OUTPUT_FORMAT_SPEC.md#aws-support-line-items).

### Split cost allocation
AWS's way of attributing a container host's cost to the pods or tasks that ran on it, using the
`split_line_item_*` columns. CURGen renders it opt-in (`output.split_cost_allocation` /
`--split-cost-allocation`): each EKS node-group hour and each ECS-on-EC2 host hour gains zero-cost
`AmazonEKS` / `AmazonECS` rows carrying the allocation, so grouping by workload totals the host's
bill while invoice totals stay put. FOCUS replaces the host's charge with one row per workload and one
for unused capacity, using its `Allocated*` columns. The pod and task inventory is synthesized, not simulated; see
[Split cost allocation](OUTPUT_FORMAT_SPEC.md#split-cost-allocation-opt-in) for what is and is not
modelled.

### Tagging policy
A scenario-level [`tagging_policy`](scenarios.md#tagging_policy) block that makes the tags on the
bill a deterministic, messy projection of each resource's **canonical tags** — the tags selectors
and `modify_tags` actually see — without mutating those canonical tags. **Protected keys**
(underscore-prefixed internal keys, `ecs-cluster` and `Name`) are never altered or dropped. The
policy can remove customer tags from a share of resources or drop required keys, show **key
variants** and **value case variants**, fill **default tags** in the projection only, and hold a
key back until its **activation** date. **Required tags** are the cost-allocation keys recorded in
`true_allocation`, which is `null` for a key a resource never canonically had. Ground truth also
writes `ground_truth/tag_truth.json` with each resource's canonical tags, allocation truth and
projection details; see [Tag truth](OUTPUT_FORMAT_SPEC.md#tag-truth-tag_truthjson).

### Cost category
A named set of ordered rules that labels line items, as in AWS Cost Categories. The first rule that
matches a line item sets its value. Declared in a scenario's
[`cost_categories`](scenarios.md#cost_categories) and shown in CUR 2.0's `cost_category` and `tags`
columns.

---

## Scenario authoring — the inputs

### Scenario
A YAML file describing a simulated organisation and timeline. Validated by `scenario.py` into a
`ScenarioConfig`. Top-level keys: `scenario_name`, `version`, `company`, `simulation`, `seed`,
`scripted_events`, `stochastic_events`, `baseline`, `patterns`, `anomalies`, `commitments`,
`marketplace_subscriptions`, `discount`, `credits`, `refunds`, `tax`, `support`, `tagging_policy`,
`cost_categories`, `traffic`, `output`, plus the two vestigial ones below.

### Scripted event
An explicit, hand-authored instruction: *"at hour 240, stop these EC2 instances"*. Carries an `hour`,
an `action` from the [generated action reference](reference/actions.md), and optionally a `selector`,
attributes and tags. The primary way scenarios describe change.

### Patterns
A reusable, repeating schedule that **compiles into scripted events** at load time
(`patterns.py`). Write "every 6 hours, add an instance" once instead of listing 60 events.

### Anomaly
A deliberately planted cost spike or drop, with a `day`, `hour`, `severity` and optional
`expected_detection`. The scenario plants it; ground truth records the ground truth for it; you test
whether your detector finds it.

### Stochastic events
Config for a **precomputed** pseudo-random timeline (`stochastic.py`) — churn in instance types,
Lambda invocations, EBS volumes, DynamoDB and RDS capacity. Randomness is resolved *before* the
simulation starts, then replayed deterministically, which keeps runs reproducible.

### Selector
The targeting expression on an event: which resources it applies to. Validated at load time against
`VALID_SELECTOR_KEYS` — an unknown key is a hard error with a did-you-mean suggestion, because a typo
used to make an event silently match nothing.

### Archetype
A reusable starting point for a scenario (e.g. `scenarios/archetypes/saas_startup.yaml`). A convention
over the file format, not a distinct code path.

### Baseline resource
Infrastructure that exists *before* hour 0 — pre-existing instances, volumes, buckets — so a run has
something running at the start rather than an empty world that fills up. Each declares a
`resource_type` and `count`.

### Baseline waste
The subset of baseline resources that represent cost leakage (e.g. `orphaned_snapshots`). An unknown
waste type is a load error.

### Payer / member account
AWS Organizations consolidated billing. `AccountConfig.payer_account_id` points a member account at its
payer. `bill_payer_account_id` resolves through it, so CUR reports the payer while
`line_item_usage_account_id` keeps the member. Single-level only — chained hierarchies are rejected.
Standalone accounts (the default) are unaffected.

---

## Run mechanics — flags and modes

### Seed
The integer driving all randomness. Same seed + same scenario = byte-identical output. Two streams are
derived: `Random(seed)` for the world and `Random(seed + 1)` for the stochastic planner, so stochastic
configuration cannot shift resource IDs.

### Discrete-event simulation / SimPy
The engine advances a simulated clock event by event rather than tracking every resource every hour.
What makes long runs cheap.

### Hour tick
One simulated hour boundary. The director fires scripted events due at that hour and notifies
observers. Registered *before* the stochastic process — reversing them changes interleaving and
therefore output.

### Duration
`simulation.duration_hours`. A scripted event at or past it is now a **load-time error**, because it
previously loaded fine and then never fired.

### Fidelity
`--fidelity=full|aggregated`. `full` (the default) is hourly throughout. `aggregated` rolls usage
older than the last `output.cur.hourly_window_days` days up to one row per day; see
[OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md#daily-aggregation). With the flag unset,
`output.cur.aggregation_enabled` decides.

### Pricing fallback
When `price_<svc>()` cannot find a real rate for a `(service, region, key)`, it substitutes a
documented default (for an unknown EC2 type, commonly `$0.10/hr`) and records the miss. All 20
services cover the 36 standard regions; a fallback now means either the key is in
`provenance.omitted` (for example S3 Deep Archive storage) or the resource names something the
offer does not carry. `scenarios/teaching/multi_region.yaml` exercises real per-region rates.

### LCU
Load Capacity Unit — the usage dimension for ELB/ALB/NLB/GLB, billed alongside the fixed hourly rate.
ALB, NLB and GLB bill differently-named capacity units.

---

## Ground truth in depth

Because it's the thing most likely to confuse a new reader.

**What it is.** A per-event and per-hour record of what the bill should contain, generated
independently of the CUR renderer but from the same director and the same pricing loader.

**What it's for.** Grading your tooling. If your anomaly detector says "RDS spiked at 14:00" and
ground truth has a `state_change` for an RDS instance at 14:00, you caught the real cause. Without it
you would be eyeballing two spreadsheets hoping they agree.

**Three record types:**

| `event_type` | Emitted | Carries |
|---|---|---|
| `state_change` | Every resource transition | `previous_state`, `new_state`, `cost_delta`, resource id/type, `cause`; `cause: "demand"` records add the `demand` object (factor, attribute baselines/values, baseline/current hourly list cost) |
| `hourly_checkpoint` | Every hour | `total_expected_cost`, `cost_delta_from_previous_hour`, `active_resources`, `changes_this_hour`, `demand_variation_cost` |
| `tag_change` | Every tag mutation | `added_tags`, `modified_tags`, `removed_tags`, `cost_delta: 0.0` |

`demand_variation_cost` is the hour's ordinary demand variation — current list cost minus list
cost at the no-demand baseline attributes — so `total_expected_cost - demand_variation_cost` is
the bill at baseline demand and a detector can score real changes against that instead of against
the noisy total. It is `0.0` when demand is disabled or nothing varies.

Plus `ground_truth/anomalies.json` when the scenario defines anomalies — the detection target list.

**The correlation guarantee.** CUR rows and ground truth records land in the same hour because both are
driven by the same director at the same timestamp. That is the product; everything else is a
consequence.

**Its cost.** Ground truth re-prices *every* resource at *every* hour boundary to build checkpoints,
measured at **9.60s vs 7.00s** on `scenarios/scale/10k_resources.yaml` — roughly **27% of total
runtime**. Hence `--no-ground-truth` / `output.ground_truth_enabled: false`. **CUR output is
byte-for-byte identical with it on or off**, because CUR rows are rendered from the interval ledger,
not from ground truth. There is a test asserting exactly that.

**So do you want it?**

| You are… | Want it? |
|---|---|
| Testing cost-change or anomaly detection | **Yes** — it is the whole point |
| Checking whether a scenario produced the intended changes | **Yes** |
| Exercising CUR parsing at scale | **No** — `--no-ground-truth` is ~27% faster |
| Generating a large dataset for load/perf testing | **No** |
| Unsure | Leave it on (the default) |

---

## Known gaps

Accepted by the schema, silently ignored or partially wired. Each is a candidate for the same
"make silence illegal" treatment already applied to selector keys, out-of-range events, and unimplemented
baseline types:

- ⚠️ **`growth_curve`** and ⚠️ **`tech_mix`** — validate their shape, then nothing reads them. A valid
  `growth_curve` in a scenario has no effect whatsoever.
- ⚠️ **Pricing omissions** — a few individual keys have no AWS source (see
  `provenance.omitted`); they fall back and are recorded, not silently guessed.

See [Limitations](limitations.md) for the full list.