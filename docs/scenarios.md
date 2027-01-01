# Scenario Authoring

A scenario is a YAML file describing an estate and the changes that happen to it over time.
You only need one when the [presets](presets.md) do not fit: run it with
`curgen run --scenario FILE.yaml`. This is the full authoring reference. For the *reference
data*, see the pages generated from the code: [actions](reference/actions.md),
[selectors](reference/selectors.md), [pricing](reference/pricing.md) and
[schema](reference/schema.md).

Start from a shipped scenario rather than a blank file. `scenarios/templates/` has commented
starting points meant to be copied and edited (`curgen new` lists them and copies one for you), `scenarios/presets/` has complete companies,
`scenarios/teaching/` has small, focused examples, and `scenarios/archetypes/` has two realistic
multi-service estates. [Run and customize a scenario](guides/running-scenarios.md) walks through
running them, changing a run from the command line, and the most common edits.

---

## Top-level keys

| Key | Required | Does anything? |
|---|---|---|
| `simulation` | **yes** | Accounts, regions, start date, duration |
| `seed` | **yes** | Makes the whole run reproducible |
| `company` | **yes** | A name for the bill |
| `scripted_events` | no | Exact changes at exact hours. **The core of most scenarios.** |
| `baseline` | no | Resources that already exist, plus simulated waste |
| `stochastic_events` | no | Seeded random churn, for five services |
| `patterns` | no | Recurring calendar-driven changes, compiled into scripted events |
| `anomalies` | no | Labelled cost events, written to `ground_truth/anomalies.json` |
| `commitments` | no | Reserved Instances and Savings Plans the scenario holds (see below) |
| `marketplace_subscriptions` | no | AWS Marketplace software billed under the AWS Marketplace entity (see below) |
| `credits` | no | Credits applied to eligible AWS charges (see below) |
| `refunds` | no | Refunds billed back against an account and product code (see below) |
| `tax` | no | Tax applied to the net charge base, per billing entity (see below) |
| `discount` | no | An EDP or private-pricing discount off every service's public rate (see below) |
| `spot` | no | Scenario-declared EC2 Spot pricing: discount off on-demand and optional daily variation (see below) |
| `demand` | no | A realistic demand curve on every non-EC2 service's metered usage (see below) |
| `support` | no | An AWS Support plan fee billed monthly on AWS charges (see below) |
| `tagging_policy` | no | Deterministic, messy projection of canonical resource tags, plus tag ground truth (see below) |
| `cost_categories` | no | AWS Cost Categories: ordered rules that label every CUR 2.0 line item (see [below](#cost_categories)) |
| `traffic` | no | Declared [inter-AZ](#inter-az-data-transfer) and [inter-region](#inter-region-data-transfer) data transfer flows |
| `output` | no | Only `ground_truth_enabled` affects anything (see below) |
| `scenario_name` | no | Used for the run directory name and the output banner |
| `version` | no | Free-form |
| `growth_curve` | no | **Parsed, validated, and never read.** Reserved. |
| `tech_mix` | no | **Parsed and never read.** Reserved. |

An **unknown top-level key is a hard load error** (`extra="forbid"`), so a typo like
`base_line:` fails immediately. The same applies to unknown keys inside a `baseline.resources[]`
or `baseline.waste[]` entry. A declared **scripted-event** field that its action never reads is
different: it still loads (so annotations can live beside events), but it is reported in
`manifest.json` under `diagnostics.ignored_fields`, warned about on stderr, and fails
`--strict`. Fields a baseline service or waste type never reads are reported the same way, as are
the reserved `growth_curve` and `tech_mix` sections and a `demand` `business_hours_utc` that the
`business` cadence ignores. See [baseline](#baseline) and
[scripted_events](#scripted_events).

---

## `simulation`

All scenario times and dates are UTC. See
[Timestamp Formats](OUTPUT_FORMAT_SPEC.md#timestamp-formats) for how offsets are handled.

```yaml
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 72          # 1..8760
  accounts:
    - id: "123456789012"      # exactly 12 digits, required
      name: "Production"
      regions: ["us-east-1"]
```

`duration_hours` is capped at 8760 (one year). Each account needs `id`, `name` and at least one
region; region names must start with a real AWS prefix (`af-`, `ap-`, `ca-`, `eu-`, `il-`, `me-`,
`mx-`, `sa-`, `us-`, `us-gov-`), though the set is not otherwise validated.

**Only an account's first region is used.** Every resource in an account is placed in
`regions[0]`; further entries are accepted and ignored. For a multi-region bill, give each region
its own account and target it with `account_id` on events and baseline entries, as
`teaching/multi_region.yaml` and `templates/organization.yaml` do.

The bundled pricing snapshot covers all 36 standard regions, GovCloud included, so every
region using one of those prefixes bills from real data. A region with a valid prefix but no
pricing block (for example `eu-west-4`) is accepted by the validator and recorded as a pricing
fallback at run time.

### Consolidated billing (payer accounts)

```yaml
  accounts:
    - id: "123456789012"
      name: "Payer"
      regions: ["us-east-1"]
    - id: "234567890123"
      name: "Staging"
      regions: ["us-east-1"]
      payer_account_id: "123456789012"   # optional
```

`payer_account_id` puts the account in an AWS Organizations payer/member relationship, which
sets `bill_payer_account_id` / `bill_payer_account_name` on CUR rows while leaving the usage
account columns pointing at the member. Omit it and the account pays for itself, which is the
default and the common case.

The hierarchy is **single-level**, matching Organizations. Four things are rejected at load
time: a payer that is not in the `accounts` list, an account naming itself as its own payer, a
chained hierarchy (a payer that itself has a payer), and an id that is not 12 digits.

---

## `seed`

Required, and the basis of every reproducibility guarantee. The same scenario plus the same
seed produces byte-identical CUR and ground truth, independent of `PYTHONHASHSEED` — the
set-ordering nondeterminism that used to qualify this is fixed and guarded by
`tests/test_hash_seed_independence.py`. Byte-identity still holds only within one pyarrow version;
see [Limitations](limitations.md#correctness-and-reproducibility).

`--seed N` on the CLI overrides the file. The stochastic planner draws from its own generator
seeded `seed + 1`, so adding or removing stochastic configuration does not perturb the resource
IDs that the main generator produces.

---

## `scripted_events`

The main event list. Each entry names an hour and an action:

```yaml
scripted_events:
  - hour: 0
    action: launch_instances
    count: 10
    instance_type: t3.micro

  - hour: 24
    action: terminate_instances
    count: 5
    selector: "instance_type=t3.micro"
```

Two rules are enforced **at load time**, both of which have caught real bugs:

- **Entries must be in chronological order.** Out-of-order entries are rejected. Equal hours
  are fine.
- **No event may sit at or past `duration_hours`.** `hour == duration_hours` counts as past,
  because such an event could never fire.

Beyond `hour` and `action`, a `ScriptedEvent` accepts roughly 90 service-specific fields
(`count`, `instance_type`, `volume_type`, `desired_size`, `engine`, …). An unrecognised *field*
is accepted and warned about rather than rejected, and a declared field that the chosen action
never reads is treated the same way. Both are recorded in `manifest.json` under
`diagnostics.ignored_fields`, logged once per distinct action and field, and fail `--strict`;
an unrecognised *action* is still a hard error — so a misspelled action can never silently do
nothing.

Scripted events that silently do nothing, or do something suspect without selecting a resource to
refuse, are recorded under `diagnostics.event_warnings`: `create_eks_nodegroups`,
`create_ecs_services` and `run_ecs_tasks` with no existing cluster (or an explicit `cluster_name`
that matches no existing cluster, where the resource is still created and billed),
`modify_instance_type` with no `new_instance_type`, and any update that sets none of its fields.

`launch_instances` accepts `purchase_option: on_demand | spot` (default `on_demand`), and
`interrupt_spot_instances` terminates running Spot instances using `count`/`selector` like
`terminate_instances`. See [`spot`](#spot) for the required pricing block and interruption
semantics.

A create action with an explicit name (`bucket_name`, `queue_name`, `topic_name`,
`log_group_name`, `cluster_name`, `service_name`, `domain_name`, `endpoint_name`) uses that name
verbatim when `count` is 1 or omitted. With `count` above 1 the name is treated as a base and
each created resource gets a seeded hex suffix, so one batch can never collide with itself; for
FIFO SQS queues and SNS topics the suffix goes before the trailing `.fifo`. Leaving the name out
keeps the existing generated-name behaviour unchanged.

Two service inputs are opt-in and leave the default bill unchanged. `create_kms_keys` accepts
`key_manager: CUSTOMER | AWS` (default `CUSTOMER`): an AWS managed key pays no monthly key fee,
only requests, and cannot be disabled or deleted, so those actions are refused and reported as
usual. `create_s3_buckets` accepts `data_transfer_gb` (monthly GB sent out to the internet,
default 0), billed on the S3 `DataTransfer-Out-Bytes` line at AWS's
[volume tiers](OUTPUT_FORMAT_SPEC.md#monthly-volume-tiers); S3 baseline entries take the same field.
It does not follow the [`demand`](#demand) curve. S3 has more optional usage in
[S3 storage classes](#s3-storage-classes).

`create_bedrock_endpoints` and `update_bedrock_endpoints` accept `iam_principal`, the ARN of the IAM
user, role or assumed-role session that calls the model. It fills `line_item_iam_principal` on the
endpoint's rows, as AWS does when an export includes IAM principal data, and changes no cost. Use a
principal in the endpoint's own account, since AWS bills the caller's account:

```yaml
  - hour: 0
    action: create_bedrock_endpoints
    account_id: "200000000001"
    endpoint_name: "assistant"
    model_id: "Nova 2.0 Lite"
    hourly_input_tokens: 2000000
    hourly_output_tokens: 300000
    iam_principal: "arn:aws:sts::200000000001:assumed-role/assistant-v1/prod"
```

A name can be used again once the resource that held it is deleted, as on AWS. Both resources
report the same resource ID, but each keeps its own tags, settings, cost and ground truth history.
Deleting takes seconds to minutes, so put the delete in an hour after the first create and before
the second. A name that is certain to be still in use is rejected at load time, counting compiled
patterns and anomalies as well as scripted events and baseline resources. When that depends on
what a delete's `selector` or `count` picks, the scenario loads, and the run stops with an error
naming the event if the resource is still there.

`delete_eks_clusters` refuses a cluster that still has node groups, as AWS does. Script
`delete_eks_nodegroups` first; the same hour is enough.

Every action, with descriptions: [`reference/actions.md`](reference/actions.md).
Every selector key: [`reference/selectors.md`](reference/selectors.md).

Two kinds of action are easy to miss, because neither creates or destroys anything:

- `modify_instance_type` changes an instance's type while the resource stays the same. It does
  **not** stop and start the instance for you: like AWS, it only accepts a stopped instance and
  refuses a running one (a `refused_actions` diagnostic). Script `stop_instances`,
  `modify_instance_type` and `start_instances` at successive hours, as
  `templates/rightsizing.yaml` does.
- `update_*` actions change a usage-volume attribute mid-life, which models cost drift with no
  infrastructure change at all.

### S3 storage classes

A bucket bills storage for its `storage_class`, and nothing else until you declare more. These
fields work on `create_s3_buckets` and on `baseline` S3 entries:

| Field | Meaning |
|---|---|
| `retrieval_gb` | GB read per month from `STANDARD_IA`, `ONEZONE_IA`, `GLACIER_IR` or `GLACIER`, which charge for it. Any other class is an error |
| `retrieval_speed` | `standard` (default) or `bulk`, on `GLACIER` only. Bulk retrieval is free |
| `access_tiers` | How an `INTELLIGENT_TIERING` bucket's data is divided: shares of `frequent`, `infrequent`, `archive_instant`, `archive` and `deep_archive` that add up to 1. The default is all `frequent` |
| `object_count` | Number of objects. Intelligent-Tiering charges a monitoring fee for each, and a lifecycle transition charges a request for each. The default, 0, bills neither |

Three actions change a bucket later:

- `transition_s3_buckets` moves the objects to `storage_class` as a lifecycle rule does, and bills
  one transition request per object, once. A move AWS does not allow, such as `GLACIER` to
  `STANDARD_IA`, is a refused action.
- `update_s3_bucket_access` changes `retrieval_gb`, `retrieval_speed` or `access_tiers`. A
  setting the bucket's class does not have is a refused action.
- `update_s3_bucket_storage` changes `storage_gb`, `object_count` or `storage_class`. A new class
  here means the data was rewritten, so no transition requests are billed.

**Deleting early costs money.** The four classes in the `retrieval_gb` row have a minimum storage
duration: 30 days for the two infrequent-access classes and 90 for the two Glacier ones. Data that
leaves sooner, because the bucket is deleted, shrunk or moved to another class, is billed at once
for the rest. Data in a `baseline` bucket is already past the minimum. See
[Limitations](limitations.md#cost-model) for how CURGen tracks age.

```yaml
baseline:
  resources:
    - service: s3
      bucket_name: "media-library"
      storage_class: INTELLIGENT_TIERING
      storage_gb: 80000
      object_count: 40000000
      access_tiers: {frequent: 0.25, infrequent: 0.35, archive_instant: 0.4}

    - service: s3
      bucket_name: "raw-logs"
      storage_gb: 60000
      object_count: 15000000
      tags: {Name: raw-logs}

scripted_events:
  - hour: 48
    action: transition_s3_buckets
    selector: "tag:Name=raw-logs"
    storage_class: GLACIER_IR
```

`teaching/s3_storage_classes.yaml` is the worked example, with an early delete and a labelled
retrieval spike.

### Athena

Athena bills SQL queries in two ways, each with its own resource:

```yaml
  - hour: 0
    action: create_athena_workgroups
    workgroup_name: "ad-hoc"
    monthly_tb_scanned: 40
  - hour: 0
    action: create_athena_capacity_reservations
    reservation_name: "dashboards"
    dpus: 24
```

- **A workgroup** bills `monthly_tb_scanned`, the data its queries scan, in even hourly shares of a
  730-hour month. The default is 1 TB. It follows the [`demand`](#demand) curve.
- **A capacity reservation** bills its `dpus` (data processing units) for every hour it is active,
  whether or not a query runs. AWS sells reservations of 4 DPUs or more in steps of 4, and CURGen
  rejects any other size. The default is 4.

AWS does not charge for data scanned by queries that run on a reservation. CURGen does not link the
two, so when you move a workgroup onto a reservation, lower its `monthly_tb_scanned` with
`update_athena_workgroups` as well.

To script a runaway scan, raise `monthly_tb_scanned` in an [anomaly](#anomalies) and restore it in a
later scripted event. The value is always a monthly rate: 730 TB a month is 1 TB an hour, however
long it lasts.

AWS does not sell reservations in every region. In the regions where it does not, CURGen uses a
default rate and reports a pricing fallback in `manifest.json`, which `--strict` turns into an error.

### Glue

Glue bills Spark jobs and crawlers by the DPU-hour (data processing unit) while they run, and the
Data Catalog for what it holds:

```yaml
  - hour: 0
    action: create_glue_jobs
    job_name: "nightly-etl"
    dpus: 20
    start_hour_utc: 1
    run_minutes: 90
  - hour: 0
    action: create_glue_crawlers
    crawler_name: "lake"
    start_hour_utc: 3
    run_every_hours: 6
    run_minutes: 15
  - hour: 0
    action: create_glue_catalogs
    stored_objects: 2000000
    monthly_requests: 10000000
```

**Jobs and crawlers run on a fixed daily schedule.** A run starts on the hour at `start_hour_utc`
(default 0) and every `run_every_hours` after it (default 24, and always a divisor of 24), and lasts
`run_minutes`. Only the hours a run touches are billed, each for its share of the run: the 90-minute
job above bills 20 DPU-hours at 01:00 and 10 at 02:00. The [`demand`](#demand) curve does not change
runs.

| | `dpus` | `run_minutes` |
|---|---|---|
| Job | 2 or more, default 10 | 1 or more, default 60 |
| Crawler | 1 or more, default 2 | 10 or more (AWS's billing minimum), default 10 |

- A run must end before the next one starts. A scenario that says otherwise is rejected, and an
  update that would cause it is refused.
- A resource created in an hour when a run is due starts at its next scheduled hour.
- An update applies from the next run, including one that starts in the same hour. A run in progress
  keeps its settings. Deleting the resource ends the charge at once.
- `execution_class: FLEX` bills a job at the lower Flex rate. AWS does not sell Flex in every region.
  Where it does not, CURGen uses a default rate and reports a pricing fallback in `manifest.json`,
  which `--strict` turns into an error.

**An account has one Data Catalog per region**, so `create_glue_catalogs` takes no name or count, and
creating a second one is an error. It bills `stored_objects` (default 100,000) and
`monthly_requests` (default 1,000,000) in even hourly shares of a 730-hour month. AWS's free first
million of each is not subtracted. Jobs, crawlers and Athena queries do not add requests to it.

### Placement: Availability Zone

Zonal products (EC2, EBS, RDS, ElastiCache, OpenSearch, Redshift) bill in one Availability Zone of
their region. With no pin, the zone is derived from the resource ID: fixed by the seed, and
spread across the region's zones rather than all landing in `<region>a`. Set `availability_zone`
on an event to put every resource that event creates in one zone:

```yaml
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: c5.large
    availability_zone: us-east-1a   # must be a zone of the event's region
```

The zone has to exist in the region the event resolves to; a zone from another region is a run
error naming the event and hour. Pinning changes no resource IDs or random draws, so it moves
billing only. Baseline resource groups take the same key (see [baseline](#baseline)).

### Capacity reservations

An EC2 On-Demand Capacity Reservation holds capacity for one instance type and platform in one
zone, and bills whatever part of it no instance uses. Declare one in the baseline or create it with
an event; both need `instance_type` and `availability_zone`:

```yaml
baseline:
  resources:
    - service: capacity_reservation
      instance_type: m5.large
      instance_count: 4             # how many instances it holds; default 1
      availability_zone: us-east-1a
      tags: {team: web}

scripted_events:
  - hour: 24
    action: create_capacity_reservations
    instance_type: c5.xlarge
    instance_count: 2
    operating_system: Windows       # default Linux
    availability_zone: us-east-1b

  - hour: 48
    action: modify_capacity_reservations
    selector: "tag:team=web"
    instance_count: 2

  - hour: 72
    action: cancel_capacity_reservations
    selector: "tag:team=web"
```

`count` is the number of separate reservations, not their size. Any running On-Demand instance in
the same account with the same type, platform and zone fills the reservation without being told to,
including one that was already running, and gives the place back when it stops. Pin the instances'
zone, or they may start somewhere else. Cancelling a reservation leaves its instances running at
the On-Demand rate. Select one by `capacity_reservation_id`, `instance_type`, `operating_system` or
tag.

Rows and columns are in the [Output Format Spec](OUTPUT_FORMAT_SPEC.md#ec2-capacity-reservations);
the matching rules AWS leaves open are in [Limitations](limitations.md#cost-model).

### SageMaker

SageMaker bills by the instance hour, at a price that depends on the ML instance type and on what it
is used for. Three resources cover it, each with its own
[actions](reference/actions.md#sagemaker):

| Resource | Bills | Ends |
|---|---|---|
| Real-time endpoint | every hour it exists, for each of its `instance_count` instances, used or not | when it is deleted |
| Notebook instance | while it is running | when it is stopped or deleted |
| Job (`job_type: training`, `processing` or `transform`) | while it runs | on its own, after `duration_hours` |

```yaml
scripted_events:
  - hour: 0
    action: create_sagemaker_endpoints
    endpoint_name: ranker
    instance_type: ml.m5.xlarge
    instance_count: 2
  - hour: 2
    action: create_sagemaker_jobs
    job_name: fit-ranker
    job_type: training
    instance_type: ml.g5.xlarge
    duration_hours: 6
  - hour: 48
    action: update_sagemaker_endpoints
    selector: "endpoint_name=ranker"
    instance_count: 4
```

- **A job needs `duration_hours`**, and bills that many hours starting with the hour after it is
  created, because starting up is free. `stop_sagemaker_jobs` ends one early. AWS has no way to
  change or delete a job, so there is no such action.
- **`job_name` is a base name.** AWS never lets a job name be used twice in an account and region,
  so every job gets a suffix.
- **A running notebook instance can't be changed or deleted.** As in AWS, stop it first and wait for
  the next hour; otherwise the event is refused and reported.
- **Not every type is sold for every use.** When the bundled prices have no rate for a type and use,
  the run records a pricing fallback instead of using another use's rate. The bundled types and
  uses are in the [pricing reference](reference/pricing.md).

`teaching/sagemaker_instance_hours.yaml` runs all three beside an idle endpoint and a forgotten
notebook.

### Amazon VPC networking

AWS bills public IPv4 addresses, interface endpoints (AWS PrivateLink) and Transit Gateways as
Amazon VPC. Nothing else in a scenario creates them, so each one is a scripted event:

```yaml
scripted_events:
  - hour: 0
    action: create_public_ipv4_addresses
    count: 4
    address_status: in_use           # or idle; default in_use
    tags: {app: web}

  - hour: 24
    action: update_public_ipv4_addresses
    selector: "tag:app=web"
    count: 1
    address_status: idle             # kept, but attached to nothing

  - hour: 0
    action: create_vpc_endpoints
    endpoint_service: ecr.dkr        # default secretsmanager
    availability_zone_count: 3       # 1 to 6, each billed hourly; default 1
    gb_per_hour: 20.0                # data it processes; default 0

  - hour: 0
    action: create_transit_gateways
    account_id: "111122223333"       # the owner, who pays nothing for it
    transit_gateway_name: core

  - hour: 0
    action: create_transit_gateway_attachments
    account_id: "222233334444"       # the VPC's account, which pays
    transit_gateway_name: core
    gb_per_hour: 5.0                 # data this VPC sends; default 0
```

**An idle address still costs money.** AWS charges for an address whether or not it is in use and
reports the two under different usage types. To start a run with idle ones, use the
`idle_public_ipv4` [waste type](#waste).

**A Transit Gateway can be shared across accounts.** An attachment finds the Transit Gateway by
`transit_gateway_name` in its own region, in any account, or takes the first one created there when
the name is left out. [AWS](https://aws.amazon.com/transit-gateway/pricing/) bills the attachment's
hours to the account that owns the attached VPC, and the data to the account whose VPC sends it, so
both land on the attachment's `account_id`. An attachment with no Transit Gateway to join is
reported in `diagnostics.event_warnings`, and a Transit Gateway that still has attachments
refuses to be deleted.

**`gb_per_hour` follows the [demand curve](#demand)** on endpoints and attachments, unless demand is
off. `teaching/vpc_networking.yaml` shows all of this across three accounts. What AWS bills as
Amazon VPC and CURGen does not model is in [Limitations](limitations.md#cost-model).

### EBS snapshots

A snapshot is its own billed resource. It bills for the data it stores, and stays when its volume is
deleted. Take one of an existing volume, then archive, restore or delete it:

```yaml
baseline:
  resources:
    - service: ebs
      size_gb: 500
      tags: {Name: orders-db}
    - service: ebs_snapshot         # the volume must be listed above it
      source_volume_name: orders-db # default: every volume of the account, in turn
      stored_size_gb: 400           # default: the whole volume
      age_days: 60

scripted_events:
  - hour: 24
    action: create_snapshots
    selector: "tag:Name=orders-db"  # selects volumes, not snapshots
    changed_percent: 5              # stores 5% of 500 GB

  - hour: 48
    action: archive_snapshots
    selector: "source_volume_name=orders-db"
    min_age_days: 45                # only snapshots at least this old

  - hour: 72
    action: restore_snapshots
    selector: "storage_tier=archive"
    restore_days: 2                 # omit for a permanent restore

  - hour: 96
    action: delete_snapshots
    selector: "source_volume_deleted=true"
```

**Size.** The first snapshot of a volume is full: it stores the whole volume, or `stored_size_gb` if
less was written. `changed_percent` is ignored on it, so one repeated event can take the first
snapshot and every later one. A later snapshot stores only what changed, so it needs
`changed_percent` or `stored_size_gb`; without either, the event is refused and reported in
`diagnostics.refused_actions`. `full_size_gb` sets what a full copy holds when that differs from the
default, which is the previous snapshot's.

**Archive.** The archive tier always stores the full copy. Restoring bills the data once, and a
temporary restore bills in both tiers until it ends. Deleting or permanently restoring a snapshot
before its 90 days in the archive are over bills the rest of them at once.

**Choosing snapshots.** Select them by `source_volume_name`, `source_volume_id`, `snapshot_id`,
`storage_tier`, `source_volume_deleted` or tag. A snapshot has only the tags its own event or entry
gives it; `source_volume_name` is the volume's `Name` tag when the snapshot was taken. As with
volumes, `delete_snapshots` with a selector and no `count` deletes every match, and the other
actions default to one. A volume created in the same hour is not ready to be copied yet.

Rows are in the [Output Format Spec](OUTPUT_FORMAT_SPEC.md#ebs-snapshots), and what is simplified in
[Limitations](limitations.md#cost-model).

### CloudWatch metrics, alarms and dashboards

```yaml
scripted_events:
  - hour: 0
    action: create_cloudwatch_metrics
    metric_namespace: "Shop/Checkout"
    metric_count: 400
    monthly_requests: 2000000            # PutMetricData
    monthly_metrics_requested: 5000000   # read through GetMetricData

  - hour: 0
    action: create_cloudwatch_alarms
    alarm_name: "checkout-errors"
    alarm_type: high_resolution          # or standard (the default), or composite
    metric_count: 2

  - hour: 0
    action: create_cloudwatch_dashboards
    dashboard_name: "checkout"
    metric_count: 120

  - hour: 30
    action: update_cloudwatch_metrics
    selector: "metric_namespace=Shop/Checkout"
    metric_count: 250000
```

- **A metric group is one resource.** `metric_count` is how many custom metrics it holds. AWS counts
  every distinct set of dimensions as a metric, so adding a dimension such as a customer ID
  multiplies it. Custom metrics reach cheaper [volume
  tiers](OUTPUT_FORMAT_SPEC.md#monthly-volume-tiers) as the month's usage grows.
- **The bill does not name a metric group.** Its rows have no resource ID and no tags, so tags on a
  group only help selectors and ground truth. Tags on alarms and dashboards reach the bill.
- **Alarms bill by what they evaluate.** A standard or high-resolution alarm is billed once for each
  metric in `metric_count`. A composite alarm is billed once, takes no `metric_count`, and cannot be
  updated.
- **A dashboard has no region.** An event's `region` does not apply to it.

`teaching/cloudwatch_metric_spike.yaml` shows all of them. For log groups, use `create_log_groups`.
[Limitations](limitations.md#cost-model) lists what is not modelled.

### Inter-AZ data transfer

Zones only matter for cost once traffic crosses between them. A scenario declares those flows
under `traffic.inter_az`; nothing else about network traffic is inferred (see
[Limitations](limitations.md#cost-model)).

```yaml
baseline:
  resources:
    - service: ec2
      count: 4
      instance_type: m5.large
      availability_zone: us-east-1a
      tags: {role: web}
    - service: rds
      count: 2
      db_instance_class: db.r5.large
      engine: postgres
      availability_zone: us-east-1b
      tags: {role: db}

traffic:
  inter_az:
    - name: web-to-db                 # optional; unique when supplied
      from_selector: "tag:role=web"
      to_selector: "tag:role=db"
      gb_per_hour: 10.0               # one-way GB/hour between the groups
      start_hour: 0                   # default 0
      end_hour: 24                    # default: the end of the simulation
      pattern:                        # optional; default constant
        type: seasonal
        amplitude: 4.0
        period_hours: 24
```

**Groups are selectors over zonal resources.** `from_selector` and `to_selector` use the same
grammar as every other selector ([reference/selectors.md](reference/selectors.md)), but only
products that bill in a zone can join a group: EC2, EBS, RDS, ElastiCache, OpenSearch and Redshift.
A regional or global product has no zone to pair, so a selector that matches only those leaves the
group empty. `account_id` narrows both groups to one account when a bill spans several.

**Groups bind once, when the flow starts.** The selectors run at `start_hour` and their result is
final: a resource created afterwards never joins the flow, and the zone pairs the flow found stay
its zone pairs for its whole window. A flow whose group selects nothing, or whose two groups are
confined to a single zone, is skipped with a warning rather than silently billing nothing — it is
a `zero_match_events` diagnostic whose action is `inter_az_traffic`, so `--strict` exits 3 on it.

**Zone pairs split the volume and are billed both ways.** Each distinct source zone and each
distinct destination zone contributes one representative resource, and the hourly volume is divided
equally across the pairs whose zones differ; pairs within one zone carry no traffic. Every differing
pair is billed in **both** directions at AWS's regional data-transfer rate, as `AmazonEC2`
`DataTransfer-Regional-Bytes` usage. The sender row's `line_item_availability_zone` is the source
zone and the receiver row's is the destination zone, and both rows fill the six `product_from_*` /
`product_to_*` columns. In the example above, four web instances in
`us-east-1a` and two databases in `us-east-1b` make one differing pair, so the flow bills 10 GB out
and 10 GB back per hour.

**`pattern` shapes the hourly volume.** Omitted, the volume is a constant `gb_per_hour`. `type` is
`constant`, `linear`, `step`, `seasonal` or `seeded_random`, and the remaining keys tune the types
that use them (`amplitude`, `period_hours`, `growth_rate`, `step_hour`, `noise_scale`, `seed`, and
the `min_gb_per_hour` / `max_gb_per_hour` clamps). The pattern is evaluated against hours since
`start_hour`, is clamped at zero, and produces the hourly volume that is then split across the zone
pairs — so `gb_per_hour` is the rate the pattern modulates, not a fixed transfer.

How these rows look column by column is in the [Output Format Spec](OUTPUT_FORMAT_SPEC.md), and
which columns are in scope in the [schema reference](reference/schema.md).

### Inter-region data transfer

Traffic between two regions is declared under `traffic.inter_region`. It takes the same selectors,
volume, window and `pattern` as an inter-AZ flow, plus the two regions:

```yaml
traffic:
  inter_region:
    - name: dr-replication            # optional; unique across both kinds of flow
      from_region: us-east-1          # sends the traffic, and pays for it
      to_region: us-east-2
      from_selector: "tag:role=primary-db"
      to_selector: "tag:role=replica-db"
      from_account_id: "111122223333" # optional account filter, one per side
      to_account_id: "222233334444"
      gb_per_hour: 10.0
```

**Each side is usually its own account.** An account's resources all sit in the first region it
declares, so the scenario needs an account in each region. A region that is unknown, the same on both
sides, or never used by the accounts is an error when the scenario loads.

**Each flow bills two rows an hour, and only one costs money.** The source region gets
`USE1-USE2-AWS-Out-Bytes` at AWS's rate for the pair; the destination region gets
`USE2-USE1-AWS-In-Bytes` for the same GB at $0. Each row takes its account, tags and Availability Zone
from the lowest resource ID its selector matches in that region. The volume is never split across
zones, because zones do not change the price.

**The rate depends on the pair.** Most source regions charge one rate for most destinations, with
exceptions such as `us-east-1` to `us-east-2` at half the usual rate; the
[pricing reference](reference/pricing.md#data-transfer) lists them all. AWS publishes no rate for two
pairs, from `ap-southeast-3` to `ap-northeast-3` and to `sa-east-1`. Those bill the source region's
usual rate and count as a pricing fallback, so `--strict` catches them.

**Selectors match the same zonal products, and bind at `start_hour`.** A side that selects nothing
skips the flow with a `zero_match_events` diagnostic whose action is `inter_region_traffic`.
[`scenarios/teaching/inter_region_traffic.yaml`](https://github.com/danjellesma/curgen/blob/main/scenarios/teaching/inter_region_traffic.yaml)
is a complete example.

### The hour offset

An event scripted at hour *H* is first visible in the `hourly_checkpoint` ground-truth record at
hour *H+1*, because a checkpoint reports the delta of the hour that just closed. In CUR rows the
change appears in the hour interval beginning at *H*. If you are writing a detector against
ground truth, that +1 matters.

---

## `baseline`

Resources that already exist before the simulation window opens — the estate you inherited
rather than the one you built. This is what makes cost-*attribution* testing possible, since
there is no creation event to attribute the baseline spend to.

```yaml
baseline:
  resources:
    - service: ec2
      count: 8
      instance_type: t3.medium
      age_days: 120
      tags: {team: engineering, env: prod, Name: web-server}

    - service: rds
      count: 1
      db_instance_class: db.r5.large
      engine: postgres
      multi_az: true
      age_days: 300

    - service: dynamodb
      count: 4
      billing_mode: PROVISIONED
      read_capacity_units: 25      # note: not `rcu`
      write_capacity_units: 10     # note: not `wcu`
      table_class: STANDARD_IA     # default STANDARD
      tags: {team: data}

  waste:
    - type: stopped_instances
      count: 3
      instance_type: t3.large
      age_days: 45
      tags: {env: dev}
```

A group can pin `availability_zone: us-east-1c` to place all `count` resources in one zone; omit
it and each resource's zone is derived from its ID (spread across the region, fixed by the seed).
That key is how you make a zonal RI's zone line up with the estate it covers — see
[Placement: Availability Zone](#placement-availability-zone). An EC2 group can also set
`purchase_option: spot` (default `on_demand`; requires the [`spot`](#spot) block and Shared
tenancy).

### Only 9 of the 25 services can be baseline resources

`ec2`, `ebs`, `elb`, `lambda`, `dynamodb`, `rds`, `elasticache`, `s3`, and SageMaker as
`sagemaker_endpoint` or `sagemaker_notebook`. The other sixteen are rejected with a message
pointing you at `scripted_events`. Every service is fully usable via scripted events; only the
baseline path is restricted. `service: capacity_reservation` is accepted too, for EC2
[capacity reservations](#capacity-reservations), and so is `service: ebs_snapshot`, for
[EBS snapshots](#ebs-snapshots) of volumes listed before it. A SageMaker job cannot be a baseline resource: it
ends on its own, and one that started before the simulation has no stated time left to run.

### Three things that will surprise you

1. **`state` is only behaviour on EC2, RDS and SageMaker notebooks.** The literal string `stopped` is real there —
   for EC2 it creates a stopped instance, and for RDS the instance starts stopped (billing like
   one stopped by `stop_rds_instances`) and can be started later with `start_rds_instances`.
   A `sagemaker_notebook` starts stopped too, and `start_sagemaker_notebooks` starts it.
   A stopped RDS instance is automatically restarted after seven continuous days; for a baseline
   `state: stopped` entry the seven days count from simulation start, not from `age_days`.
   On every other service `stopped` does nothing and is reported as an ignored field. The
   readability annotations `running`, `active`, `available` and `in-use` are accepted on any
   service without being reported; any other value is a load error listing the valid values. Set
   it for humans, not for behaviour.

   Usage settings are honoured on baseline entries too: `lcu_hours` on ELB, `iops` on RDS, and
   on S3 `storage_gb`, `storage_class`, `data_transfer_gb` and `bucket_name` (`bucket_name` only
   when `count: 1`). On S3 `data_transfer_gb` is monthly GB sent out to the internet (default 0),
   and the [storage class fields](#s3-storage-classes) work too.
   On DynamoDB `storage_gb` is a synonym for `storage_gb_ddb`; setting both to different values
   is a load error. Any declared field a service never reads (for example `instance_type` on an
   RDS entry) is reported in `diagnostics.ignored_fields` and fails `--strict`.

2. **Baseline resources produce no ground-truth creation records.** They bill in CUR from hour 0
   with a creation date backdated by `age_days`, but they appear in `ground_truth/*.jsonl` only
   as part of the hour-0 checkpoint — there is no `state_change` record for them, by design.
   Their cost is *not* attributed to any event, which is exactly the point: an agent should
   conclude "this spend has no explanation in the event stream."

3. **Misspelled keys under `baseline:` are a load error.** `resource:` instead of `resources:`,
   `wastes:` instead of `waste:`, or an unknown key inside a resource or waste entry, fails with
   a message naming the key and its location. A field the service or waste type never reads is
   instead recorded in `diagnostics.ignored_fields` and fails `--strict`.

Missing per-service fields get a hardcoded fallback rather than an error: an EC2 baseline with
no `instance_type` becomes `t3.micro`; RDS with no class becomes `db.t3.medium`; S3 buckets get
generated names. There are no per-service required fields.

### Waste

`baseline.waste` adds resources representing common waste patterns. Exactly eight types:
`stopped_instances`, `unattached_ebs`, `orphaned_snapshots`, `unused_alb`, `idle_rds`,
`idle_sagemaker_endpoint`, `forgotten_sagemaker_notebook`, `idle_public_ipv4`.
`orphaned_snapshots` are full [EBS snapshots](#ebs-snapshots) whose source volume no longer exists.
The two SageMaker types are in service and bill every hour.

Waste is **metadata-free**: there is no `waste.json` and no waste records anywhere. Waste
resources are indistinguishable from ordinary ones in the output except by their tags and state
— which is the point, since a realistic tagging mess is what you want to test against.

Note `WastePattern.age_days` defaults to **30**, while `BaselineResource.age_days` defaults to 0.

---

## `stochastic_events`

Seeded random churn, for **EC2, Lambda, EBS, DynamoDB and RDS only**. Instead of listing every
launch, you declare a rate and let the seeded generator do it.

```yaml
stochastic_events:
  ec2:
    launch:
      rate_per_day: [2, 5]
      instance_types:
        - {type: t3.micro, weight: 0.5}
        - {type: t3.small,  weight: 0.3}
        - {type: m5.large,  weight: 0.2}
      tags: {source: stochastic}
    terminate:
      rate_per_day: [1, 3]
      selector: "state=running"
      min_lifetime_hours: 4
  ebs:
    create:
      rate_per_day: [0, 1]
      volume_types: ["gp3"]
      size_range: [20, 100]
    delete:
      rate_per_day: [0, 1]
      min_lifetime_hours: 24
```

### `rate_per_day` means what it says, and the distinction matters

`rate_per_day: [2, 5]` is **not** five independent per-hour trials. For each calendar day the
generator draws **one** integer in `[2, 5]` and emits that many events, each placed at a uniformly
random second within that day. So `[0, 1]` gives a genuinely occasional event; `[2, 5]` gives
between two and five every single day, with no variance in *whether* something happens.

Day 0 is like any other day — there is no ramp-up, and events can fire in the first minute of
hour 0.

Everything is precomputed once when the director is constructed, from a generator seeded
`seed + 1`, so the timeline is fully deterministic and independent of what the simulation does.

### Field reference

| Service | Create | Delete |
|---|---|---|
| EC2 | `rate_per_day`*, `instance_types`*, `region`, `tags` | `rate_per_day`*, `selector`, `min_lifetime_hours` |
| Lambda | `rate_per_day`*, `runtimes`, `memory_range`, `tags` | `rate_per_day`*, `selector`, `min_lifetime_hours` |
| EBS | `rate_per_day`*, `volume_types`, `size_range`, `tags` | `rate_per_day`*, `selector`, `min_lifetime_hours` |
| DynamoDB | `rate_per_day`*, `billing_modes`, `rcu_range`, `wcu_range`, `tags` | `rate_per_day`*, `selector`, `min_lifetime_hours` |
| RDS | `rate_per_day`*, `db_instance_classes`, `engines`, `allocated_storage_range`, `tags` | `rate_per_day`*, `selector`, `min_lifetime_hours` |

`*` required. Ranges are `[min, max]` pairs with defaults: `memory_range [128, 1024]`,
`size_range [50, 500]`, `rcu_range [5, 100]`, `wcu_range [5, 50]`,
`allocated_storage_range [20, 100]`.

Notes:
- **Weights must sum to 1.0** (±0.01), and each weight must be strictly positive — a `0` weight
  is rejected. Use a small epsilon if you want "almost never".
- `min_lifetime_hours` stops the generator deleting something it just created.
- **The `*_range` lists are not bounds-checked.** A reversed range such as `size_range: [500, 50]`
  passes validation and then fails at runtime. Order matters: min first.
- Write `lambda:` in YAML, not `lambda_`.

---

## `patterns`

Recurring, calendar-driven changes. At load time every pattern is **compiled into ordinary
`scripted_events`**, so by the time the simulation runs the two are indistinguishable.

```yaml
patterns:
  - name: business_hours_web_scaling
    schedule: "weekdays 08:00-20:00"
    actions_on_start:
      - action: launch_instances
        count: 4
        instance_type: t3.medium
        tags: {team: engineering, scaling: business-hours}
    actions_on_end:
      - action: terminate_instances
        count: 4
        selector: "tag:scaling=business-hours"    # finds exactly what on_start created
```

A `PatternAction` is a `ScriptedEvent` **without the `hour`**, plus `count`, `selector`,
`instance_type`, `desired_size` and `tags`. Anything else you write rides through to the
compiled event.

The tag-then-select handshake above is the idiom: tag what you create so the teardown can find
exactly that and nothing else.

### Schedule grammar

Each schedule is `<days> HH:MM` or `<days> HH:MM-HH:MM`, where `<days>` is `daily`,
`weekdays`, `weekends` or a day name with or without its plural `s` (`monday`, `mondays`,
…, `sunday`, `sundays`).

| Form | Fires | `actions_on_end`? |
|---|---|---|
| `weekdays HH:MM-HH:MM` | Every Mon-Fri, within the window | yes, at each window close |
| `daily HH:MM-HH:MM` | Every day, within the window | yes |
| `weekends HH:MM-HH:MM` | Every Sat-Sun, within the window | yes |
| `mondays HH:MM-HH:MM` (any day name) | Every Monday, within the window | yes |
| `daily HH:MM` | Once per day, one-shot | **no** |
| `weekdays HH:MM` | Once per weekday | **no** |
| `weekends HH:MM` | Once per weekend day | **no** |
| `mondays HH:MM` (any day name) | Once per that weekday | **no** |

Rules that bite:

- **The whole string must match one of the forms above.** Trailing text such as
  `daily 09:00-17:00 except fridays` is rejected when the scenario loads.
- **`HH:MM` must be zero-padded.** `daily 9:00` is rejected. Hours are `00`-`23` and minutes
  are `00`-`59`; `24:00` is accepted only as the end of a range and means midnight at the end
  of that day (`daily 24:00` is rejected). Start and end must differ.
- **An end earlier than the start is overnight and lands on the next day**, whatever that
  day is: `weekdays 22:00-06:00` closes Friday's window on Saturday at 06:00. Whether a range
  is overnight is decided on the full `HH:MM`, including minutes. A window that would have
  started before the simulation does not emit an end event on day 0.
- **Minutes are parsed and then discarded** — events snap to the hour boundary.
- **`actions_on_end` is never emitted on the one-shot forms.** Use a range form if you need a
  teardown.

Day *N* is simulation day *N* counted from `start_date`, matched on the calendar weekday of that
date. `start_date`'s time of day is irrelevant. The day selector applies to the day a window
opens; an overnight range closes on the following day.

Events that fall past `duration_hours` are dropped with a warning rather than rejected — unlike
`scripted_events`, where the same situation is a hard error.

Because patterns vanish into `scripted_events`, **`--dry-run` over-reports the event count** on a
pattern scenario, and nothing in the ground truth records that an event came from a pattern.

---

## `anomalies`

A labelled cost event, for evaluating a detector against a known answer.

```yaml
anomalies:
  - name: forgotten_test_rds
    day: 8
    hour: 10
    description: "QA created test RDS instances that were never cleaned up"
    severity: medium          # low | medium | high | critical
    events:
      - action: create_rds_instances
        count: 2
        db_instance_class: db.r5.large
        engine: postgres
        tags: {team: qa, env: test}
    expected_detection:
      cost_delta_per_hour: 0.5063
      explanation: "2 test RDS instances, likely forgotten after the QA sprint"
      affected_service: rds
      affected_team: qa
```

`day` is a **0-indexed simulation day**; the absolute hour is `day * 24 + hour`. Every entry in
`events` lands on that one hour — an anomaly cannot span hours.

Output goes to `ground_truth/anomalies.json`: a JSON array in declaration order, one object per
anomaly, carrying `name`, `day`, `hour`, `sim_hour`, `description`, `severity`, and — only if you
declared it — `expected_detection`, plus an `observed` object recording what actually happened:
`status` (`fired`, `not_fired` or `unattributed`), event counts, `first_change_at`,
`cost_delta_per_hour`, `ended_at`, `resource_ids`, `product_codes`, `services` and `account_ids`.
The full schema is in [Anomalies](OUTPUT_FORMAT_SPEC.md#anomalies-anomaliesjson), and
[Test anomaly detection](guides/anomaly-detection.md#scoring-a-detector) explains how `curgen
score` uses it.

### Three traps

1. **Check `observed.status`, not just presence in `anomalies.json`.** Every declared anomaly is
   still listed, but `observed.status` says whether it `fired`, was `not_fired` (its events ran
   but produced no attributed cost change), or is `unattributed` (no resource-level attribution,
   such as a commitment purchase, exchange or expiry, or no events). `curgen score` lists `not_fired`
   entries separately and never counts them as missed. A run still makes a no-op loud: a selector
   that matches nothing is a `zero_match_events` entry, and a matched resource the action refuses
   (wrong type, wrong state, a `PAY_PER_REQUEST` table for `update_table_capacity`) is a
   `refused_actions` entry. Both appear in `manifest.json`, as do ignored fields and silent event
   warnings, and `--strict` exits 3 on any of them. Run your scenario with `--strict`.
2. **`count` takes the lowest IDs among everything the selector matches.** Selection is scoped
   to the action's target type ([reference/actions.md](reference/actions.md)), but not beyond
   that. `update_table_capacity` with `selector: "tag:team=data"` and `count: 3` takes any three
   DynamoDB tables carrying that tag, stochastic ones included. Narrow the selector to the
   resources you mean, e.g. `tag:team=data,tag:env=prod,billing_mode=PROVISIONED`.
   `mid_size_saas/dynamodb_capacity_explosion` hit stochastic tables this way.
3. **For your own scenarios, `expected_detection` is annotation.** Nothing at run time compares
   `cost_delta_per_hour` to the actual delta. A wrong value produces a wrong answer key, not an
   error. For the shipped archetypes, `teaching/athena_queries.yaml` and `teaching/glue_etl.yaml` it *is* checked: `TestAnomalyCostDelta` in
   `tests/test_anomaly_verification.py` asserts each one exactly, and `TestCommitmentAnomalies`
   asserts the annotations in `teaching/commitment_anomalies.yaml` the same way. The `events` list
   is **not** written to the file.

An anomaly at or past `duration_hours` is a load error. It used to be skipped with a warning
while staying in `anomalies.json`.

`anomalies.json` is only produced when ground truth is enabled; there is no way to emit it on its
own.

---

## `commitments`

Reserved Instances and Savings Plans the scenario holds. Commitments change what covered usage
costs, so the same estate bills differently depending on this section.

```yaml
commitments:
  - type: reserved_instance
    name: "ri-regional-m5"
    region: us-east-1
    instance_type: m5.large
    count: 2
    scope: Region
    payment_option: Partial Upfront
    term: 1yr
    owner_account_id: "200000000000"
    sharing_enabled: true
    discount_rate: "0.40"

  - type: savings_plan
    name: "sp-compute"
    offering_type: ComputeSavingsPlans
    hourly_commitment: "0.30"
    owner_account_id: "200000000000"
    discount_rate: "0.28"
```

Two kinds:

- **`reserved_instance`** reserves EC2 capacity at a discounted rate: a family or exact instance
  type, a region (or one Availability Zone for zonal scope), a term and a payment option. Covered
  usage renders as `DiscountedUsage`; the fee side is a one-time `Fee` (a `Purchase` spanning the
  term, on its own invoice) and a monthly `RIFee`.
  A zonal RI covers only usage of its instance type in its own zone, so pin the baseline group or
  launch events it is meant to cover with `availability_zone` (see
  [Placement: Availability Zone](#placement-availability-zone)) — otherwise the covered instances
  may bill in another zone and the reservation shows as unused.
- **`savings_plan`** commits to an hourly spend rather than to instances. `ComputeSavingsPlans`
  covers EC2, ECS Fargate and Lambda; `EC2InstanceSavingsPlans` is narrowed to one region and one
  instance family. Covered usage renders as `SavingsPlanCoveredUsage`, offset by aggregated
  `SavingsPlanNegation` rows, with `SavingsPlanRecurringFee` rows alongside.

Precedence is AWS's: zonal RI, then regional RI, then EC2 Instance SP, then Compute SP, with
whatever remains billed as on-demand `Usage`.

A commitment is priced at the AWS list rate in `pricing/commitments/`. To use another rate, set
`discount_rate` (a fraction off on-demand) or `effective_rate` (an absolute hourly rate). A
commitment with no override and no published rate falls back to on-demand, recorded as a
commitment-pricing fallback, which `--strict` rejects.

A commitment listed here is a baseline commitment: an absent `start_hour` means it predates the
simulation, and a negative hour also starts it before hour 0. To buy one mid-run, script
`purchase_reserved_instance` or `purchase_savings_plan`; to swap a convertible one, use
[`exchange_reservation`](#exchanging-convertible-reserved-instances); to end one early, use
`expire_commitment` or set `duration_hours`. The actions are in
[reference/actions.md](reference/actions.md#commitments).

`sharing_enabled` (default `true`) decides whether a commitment can cover other accounts under the
same payer. The owner is served first, then linked members; see
[Consolidated billing](#consolidated-billing-payer-accounts) for the hierarchy.

### DynamoDB reserved capacity

A `reserved_instance` with `service: dynamodb` reserves provisioned capacity instead of instances:

```yaml
commitments:
  - type: reserved_instance
    service: dynamodb
    region: us-east-1
    instance_type: dynamodb.read    # or dynamodb.write
    count: 200                      # capacity units, in blocks of 100
    term: 1yr
```

It covers every provisioned Standard table in the region, across the payer family. It is always
`standard` and regional, and always has an upfront and an hourly fee. The price list calls that
payment option `Heavy Utilization`, which is the default; in `ap-southeast-6` set
`payment_option: Partial Upfront`. The three-year term is sold in fewer regions than the one-year
one.

### Exchanging convertible Reserved Instances

`exchange_reservation` gives up one or more convertible EC2 reservations for another configuration:

```yaml
scripted_events:
  - hour: 48
    action: exchange_reservation
    source_commitments: ["ri-api"]  # names or commitment IDs
    instance_type: c5.xlarge
    name: "ri-api-c5"
```

Set what should change: `instance_type`, `operating_system`, `tenancy`, `scope`,
`availability_zone` or `payment_option`. Anything left out stays as it is on the first source.
There is no `count`: the exchange returns the smallest number worth at least as much as what is
given up, and charges a true-up if the new upfront value is higher. The new reservation keeps the
end date. Naming several sources merges them, with the longest term and the latest end date.

As on AWS, the sources must be convertible, active, in one region and account and have at least 24
hours left, and a reservation paid for upfront cannot become No Upfront. The new configuration is
priced at the published convertible rate unless the event sets `discount_rate` or
`effective_rate`. An exchange that breaks a rule, or has no published price, changes nothing and is
recorded in `diagnostics.event_warnings`.

---

## `marketplace_subscriptions`

Third-party software bought through AWS Marketplace. AWS bills it, but under a separate billing
entity, with the seller as seller of record. No commitment ever touches a Marketplace charge, and no
discount does unless the scenario sets [`discount.include_marketplace`](#discount). Use this section
to test tooling that splits Marketplace spend from AWS spend, or that must leave it out of
commitment coverage.

```yaml
marketplace_subscriptions:
  - name: "observability"                 # unique; also the source of the agreement ID
    product_name: "Acme Observability Pro"
    seller: "Acme Monitoring, Inc."
    hourly_fee: "0.75"                    # USD per active hour
    end_hour: 72                          # cancelled at hour 72; omit to run to the end
    tags:
      Team: "platform"

  - name: "vulnerability-scanner"
    product_name: "Example Vulnerability Scanner"
    seller: "Example Security LLC"
    monthly_fee: "1200.00"                # USD at the start, then at each new month
    start_hour: 6
    account_id: "200000000000"            # default: the first declared account
    region: "us-east-1"                   # default: that account's first region
```

Set exactly one of `hourly_fee` and `monthly_fee`:

- **`hourly_fee`** bills one `Usage` line item for every hour from `start_hour` (default 0) up to
  `end_hour`.
- **`monthly_fee`** bills a `Fee` line item when the subscription starts and another at 00:00 UTC
  on the first of every later month it is active. Fees are not prorated. In CUR 2.0 each fee is a
  `Purchase` row spanning the charge start to the next calendar month start, with its own
  per-seller invoice.

`product_code` defaults to a stable code derived from the seller and product name, and
`usage_type` to a CURGen spelling; set either to match what your tooling expects. A product code
that looks like an AWS service code (`Amazon...`, `AWS...`) is rejected. So are a duplicate
`name`, an undeclared account or region, and a `start_hour` at or past the end of the run. How
the rows appear in CUR 2.0, FOCUS and ground truth is in the
[Output Format Spec](OUTPUT_FORMAT_SPEC.md#aws-marketplace-line-items).

Subscriptions are declared, not scripted: no action starts or cancels one, and they draw nothing
from the scenario's random seed, so adding one never changes any other row.
`teaching/marketplace.yaml` pairs both kinds with a Compute Savings Plan that has unused
commitment every hour and still covers none of the Marketplace rows.

---

## `credits`

A credit is a USD balance a scenario grants against eligible charges. It is applied to the run's
own AWS-entity usage and recurring-fee rows, never to upfront fees or Marketplace rows, so a credit
still leaves those intact. When the scenario also declares a [`discount`](#discount), the eligible
amount is the charge *after* the discount: CUR 2.0's `EdpDiscount`/`PrivateRateDiscount` line items
are part of the base, and FOCUS's netted `BilledCost` is. A discount on an upfront fee lowers the tax
base but never the credit-eligible amount, because a fee was never credit-eligible to begin with.

```yaml
credits:
  - name: "launch-credit"          # unique; also the line-item description
    amount: "12.00"                # USD balance for the whole run
    start: 2024-01-30              # first eligible day; default: the run's start date
    expires: 2024-02-02            # first ineligible day; omit to keep it live to the end
    account_ids: ["100000000001"]  # omit for every account
    product_codes: ["AmazonEC2"]   # omit for every product code
```

Credits are applied day by day, in date order. When two credits could pay for the same charge the
soonest-expiring one goes first, and declaration order breaks a tie. A credit never uses more than
its remaining balance or the eligible cost in front of it, so two credits never pay for the same
charge, and the balance carries from one billing period into the next. Each (period, credit,
account, product code) becomes one negative `Credit` line item.

## `refunds`

A refund is a one-off negative charge on one account and product code, dated inside the run.

```yaml
refunds:
  - name: "goodwill-refund"
    amount: "0.40"                 # USD refunded, rendered negative
    date: 2024-01-31               # must fall inside the run
    account_id: "100000000001"     # a declared account
    product_code: "AmazonEC2"
    resource_id: "i-0123..."       # optional; must be a resource this account billed
```

A refund becomes one `Refund` line item. It spans the whole calendar billing period in CUR 2.0 and
FOCUS, ground truth dates it to the day you give, and it lowers that key's tax base.
`resource_id` is checked against the run: naming a resource that account never billed under that
product code fails the run with an error rather than inventing a row. It is still recorded in FOCUS
and ground truth, while CUR 2.0 leaves the row's resource ID blank.

## `tax`

Tax is a rate applied to a period's net charges per `(account, product code, billing entity)`,
after credits and refunds.

```yaml
tax:
  - tax_type: "USSalesTax"
    rate: "0.08"                   # a fraction: 0.08 is 8%
  - tax_type: "VAT"
    rate: "0.20"
    billing_entity: "AWS Marketplace"   # default: "AWS"
    account_ids: ["100000000001"]       # optional; omit to tax every account
```

Each tax entry taxes the same base independently, so two entries do not compound. A key whose net
base is zero or negative gets no `Tax` row. Marketplace charges are a separate base from AWS's own:
they are taxed only by an entry naming the Marketplace entity, and AWS credits and refunds never
reduce it. A declared [`discount`](#discount) is already applied: tax is charged on the
after-discount charge, after credits and refunds, in CUR 2.0, FOCUS and ground truth alike. In CUR
2.0 a `Tax` row spans the whole calendar billing period and describes itself as `Tax for product
code <code>`.

How the rows appear in CUR 2.0, FOCUS and ground truth is in the
[Output Format Spec](OUTPUT_FORMAT_SPEC.md#credit-refund-and-tax-line-items).
`teaching/billing_adjustments.yaml` uses all three across a month boundary.

## `discount`

An agreed price below AWS's public on-demand rates: an Enterprise Discount Program (EDP)
agreement, or a rate negotiated directly with AWS. Use this section when tooling has to tell list
price from what an account actually pays, or reconcile gross to net.

```yaml
discount:
  type: edp                    # edp | private_rate
  percent: 6                   # 6% off every service by default
  services: {ec2: 10, s3: 0}   # per-service override; 0 means "not discounted"
  include_marketplace: false   # third-party spend is normally excluded
```

`percent` applies to every service and is required; `services` overrides it for named services,
which is how an agreement carves out what it does not cover. The keys are the snake_case
`resource_type` values CURGen bills under — `ec2`, `s3`, `eks_nodegroup`, `ecs_task` and so on, the
vocabulary in `curgen.discounts.DISCOUNTABLE_SERVICES`, not the selector's display names. A key
CURGen never bills under is a load error that names the offending key and lists the valid ones, and
so is any rate outside `0 <= rate < 100`.

`marketplace` is **not** a valid key. AWS's own discounts do not reach third-party Marketplace
spend, so it is out by default; set `include_marketplace: true` to discount it at `percent`. A
per-service key cannot express that, which is why it has its own flag.

`type` only chooses the vocabulary AWS uses for the charge: `edp` fills the CUR 2.0 `discount` and
net cost columns, adds `EdpDiscount` line items (keyed `edp_discount`), and the matching FOCUS
columns; `private_rate` does the same with `PrivateRateDiscount` and `private_rate_discount`.

In FOCUS the discount is reduced pricing inside the charge: `BilledCost`, `ContractedCost` and
`EffectiveCost` are the public amount net of the agreed rate, while `ListCost` stays the public
price. In CUR 2.0 the charge keeps its gross amount and the discount becomes its own negative
`EdpDiscount`/`PrivateRateDiscount` row, so gross minus the discount is net. Either way a credit or
tax declared alongside it applies to the after-discount charge (see [`credits`](#credits) and
[`tax`](#tax)), so declaring a discount lowers them.
[Discounts](OUTPUT_FORMAT_SPEC.md#discounts) has the column-by-column detail, including why per-row
`BilledCost` is not comparable with CUR 2.0's gross `line_item_unblended_cost` even though the
totals reconcile.

A discount is declared, not scripted: no action changes it and it draws nothing from the
scenario's random seed, so adding one never changes any other row. A discount whose every rate is
zero is treated as no discount at all, so it produces no empty line items.

## `spot`

EC2 Spot usage is priced from a scenario declaration, **not** from real AWS Spot prices. CURGen's
bundled price snapshot has no Spot price source, so a scenario that launches Spot instances must
say how much cheaper than on-demand Spot is. A launch with `purchase_option: spot` and no `spot`
block is a load error; there is no built-in default discount.

```yaml
spot:
  discount_percent: 65            # required, 0 < x < 100, off the on-demand rate
  instance_types: {m5.large: 70}  # optional per-type discount overrides
  price_variation_percent: 10     # optional, 0-50, default 0
```

The Spot rate is the on-demand rate for the same instance type, region, operating system and
tenancy, multiplied by `1 - discount`. `price_variation_percent` moves that rate once per UTC day
by a deterministic factor in `[1 - v, 1 + v]` derived from a hash of the scenario seed, region,
instance type and date. It never draws from the simulation random stream, is capped so Spot stays
below on-demand, and splits the interval ledger at each UTC day boundary like a demand re-pricing.
Unknown keys in the block are errors. Spot with `Dedicated` or `Host` tenancy is rejected.

Use it on `launch_instances` events, EC2 `baseline.resources` groups, and pattern/anomaly actions
with `purchase_option: spot`. Spot instances are never covered by a Reserved Instance or Savings
Plan, though their spend stays in the coverage denominator (as Fargate Spot does).
A declared [`discount`](#discount) applies to Spot like any other EC2 usage.
`interrupt_spot_instances` terminates running Spot instances; selecting an on-demand instance is
refused and recorded in `manifest.json` diagnostics. Ground-truth records for Spot carry
`purchase_option: "spot"`, an interrupted instance's records carry `interrupted: true`, and daily
re-pricing records use `cause: "spot_price"`. CUR uses `SpotUsage:<type>` with an approximate
`:SVnnn` operation suffix and keeps the public on-demand columns at the on-demand rate; FOCUS uses
`PricingCategory: Dynamic`, keeps contracted, billed and effective amounts at the Spot rate, and
prices `ListUnitPrice` and `ListCost` at the public on-demand rate so `SUM(ListCost)` matches CUR's
`SUM(pricing_public_on_demand_cost)`. Partial-hour interruption billing is not modelled: billing
stops at the next hour boundary. EKS node groups and ECS capacity on Spot are not supported, and
interruptions happen only through scripted `interrupt_spot_instances` events.

## `demand`

Flat quantities were the biggest unrealism left in a bill. Every non-EC2 resource used to bill the
same amount in every hour of the run, moving only when a scripted `update_*` event fired, so a
Lambda function, a queue and a bucket were as busy at 03:00 on a Sunday as at 15:00 on a Tuesday.
A real bill does not look like that: weekday traffic runs several times weekend traffic, business
hours peak against the night, and every resource carries its own day-to-day noise.

This block is **on by default**, so a scenario that says nothing now varies its metered usage on
the `business` cadence in `America/New_York` from 09:00 to 18:00. An existing scenario that pinned
exact per-hour quantities from its create path will bill different numbers until it sets
`demand: {enabled: false}` for flat usage or `demand: {cadence: {profile: none}}` for the previous
three-block UTC curve.

```yaml
demand:
  enabled: true                 # false restores flat quantities
  weekend_factor: 0.55          # Saturday and Sunday, against 1.0 on a weekday
  # business_hours_utc: [13, 23]  # start inclusive, end exclusive; only with cadence profile none
  off_hours_factor: 0.6         # outside business hours
  noise: 0.12                   # uniform ±12%, one draw per resource per day (local date under business cadence)
  storage_growth_pct_per_month: 3.0
  cadence:
    profile: business           # business (default) is the smooth time-zone-aware week; none restores three-block UTC
    timezone: America/New_York  # IANA name, read by the business profile
    hours: "09:00-18:00"        # local HH:MM-HH:MM, start before end
    ramp_hours: 2               # smooth hours before open and after close (0 is a step)
  trend_pct_per_month: 0.0      # compound monthly growth of elastic demand
  month_end_factor: 1.0         # multiplier on the last three UTC days of each month
  seasonality:
    profile: none               # none, retail or b2b; monthly overrides it
    amplitude: 1.0              # scales the deviation from 1.0; 0 flattens the year
    monthly: null               # optional twelve positive values, January..December
  overrides:
    sqs: {weekend_factor: 0.8}  # per-resource-type settings, replacing the block's for that family
```

| Key | Default | Effect |
|---|---|---|
| `enabled` | `true` | Whether the curve runs at all |
| `weekend_factor` | `0.55` | Multiplier on Saturday and Sunday, against `1.0` on a weekday |
| `business_hours_utc` | `[13, 23]` | The working day as UTC hours, start inclusive and end exclusive; used only with `cadence.profile: none` and ignored under the default `business` profile, where setting it is reported as an ignored field and fails `--strict` |
| `off_hours_factor` | `0.6` | Multiplier outside business hours |
| `noise` | `0.12` | Half-width of the uniform per-resource, per-day noise |
| `storage_growth_pct_per_month` | `3.0` | Monthly compound growth of storage attributes |
| `cadence.profile` | `business` | `business` is the default smooth, hourly, time-zone-aware working week; `none` keeps the three-block UTC curve and reproduces pre-change output byte for byte |
| `cadence.timezone` | `America/New_York` | IANA time-zone name the business profile evaluates its local clock in. The default was `UTC` up to 0.9.0 |
| `cadence.hours` | `"09:00-18:00"` | Local working day as `HH:MM-HH:MM`, start before end |
| `cadence.ramp_hours` | `2` | Hours of cosine-eased ramp before open and after close; `0` makes the transitions steps |
| `trend_pct_per_month` | `0.0` | Compound monthly growth (negative declines) of elastic demand, anchored at the simulation start; `-50..100` |
| `month_end_factor` | `1.0` | Multiplier on the last three UTC calendar days of each month; `0.1..5` |
| `seasonality.profile` | `none` | Yearly shape: `none`, `retail` or `b2b` |
| `seasonality.amplitude` | `1.0` | Scales the profile's deviation from `1.0`: an effective monthly value is `1 + amplitude × (raw − 1)`; `0..3` |
| `seasonality.monthly` | unset | Optional twelve positive values, January through December, replacing the named profile |

The multiplier is `weekday/weekend × business-hours/off-hours × (1 + noise)`, floored at `0.05` so
a resource never collapses to nothing at the bottom of a weekend night. It is applied by changing
the **quantity** on the resource, never the rate, so CUR 2.0, FOCUS and ground truth all render
the same interval ledger and their quantities, costs and answer key agree by construction.
Changing a rate at render time would have to be repeated identically by every renderer, and the
three outputs would drift apart the moment one of them missed it.

### Long-term variation: seasonality, trend and month-end

The curve above is the short-term shape. Three long-term knobs layer a slow multiplier on top of
it, constant within one UTC calendar day:

- **Seasonality** evaluates a monthly profile or custom twelve-month list per UTC date. Each
  effective month value `1 + amplitude × (raw − 1)` is treated as that month's level at its
  midpoint (day 15); adjacent mid-month points are joined linearly by date, and December wraps to
  January across the year boundary, so there is no step at a month boundary. `retail` peaks around
  November and December, while `b2b` dips in the northern-hemisphere summer and at year end. A
  non-null `monthly` list replaces the named profile.
- **Trend** compounds `(1 + trend_pct_per_month / 100) ** (elapsed_days / 30)` from the run's
  start UTC date, so the first day is the baseline and a negative percentage declines.
- **Month-end** multiplies blocks on the last three UTC calendar days of each month by
  `month_end_factor`.

The total elastic multiplier is the short-term factor multiplied by seasonality × trend ×
month-end. Per-resource-type damping applies to the short-term factor only, so autoscaled
capacities follow a slow seasonal or trend change in full, and the combined factor keeps the
same `0.05` floor. Storage attributes are excluded from all three: bucket bytes and retained logs
still compound only through `storage_growth_pct_per_month`. Because the long-term factor changes
at most once per UTC day and a demand block already changes at least daily, it adds no extra
interval splits. A per-type override may set `trend_pct_per_month` or `month_end_factor`
individually, but a `seasonality` override replaces the account's whole seasonality block.
`manifest.json` records the three settings, with `seasonality.monthly` as the effective twelve
values, only when at least one is moved from its default.

```yaml
demand:
  seasonality:
    profile: retail       # none, retail or b2b; monthly overrides it
    amplitude: 1.0        # 0 flattens the year, 2 doubles the deviation from 1.0
    monthly: null         # or 12 positive values, January through December
  trend_pct_per_month: 5.0   # compound growth anchored at the simulation start
  month_end_factor: 1.3      # last three UTC calendar days of each month
```

Omitting these knobs (or leaving them at their defaults) leaves output byte-identical to the
shorter-term curve alone.

### What varies, and what stays flat

The curve moves the usage attributes that a real estate does not hold constant: Lambda
invocations per hour; NAT gateway, interface endpoint and Transit Gateway data processed; CloudFront requests and data transfer; API
Gateway, SQS, SNS, KMS and Secrets Manager request or API volumes; CloudWatch Logs ingestion;
Athena data scanned; Glue Data Catalog requests and stored objects; Bedrock token counts; ELB LCU-hours; DynamoDB provisioned capacity units and on-demand request
units; an ECS service's task count; an EKS node group's desired size.

Everything priced by a flat fee or a fixed count stays exactly where the scenario put it: EC2
(already driven by fleet events and `patterns`), EBS, RDS, ElastiCache, OpenSearch, Redshift,
DynamoDB storage, CloudWatch metrics, alarms and dashboards, Athena capacity reservations, Glue job and crawler runs, the EKS cluster fee, the ECS task itself (a service's task *count* is what
bills), public IPv4 addresses, the KMS key monthly fee, Secrets Manager's per-secret fee and every RI/SP row. There is
nothing for a curve to move in a flat fee or a fixed instance count, and an EKS node group's
`desired_size` is still clamped to its own `min_size`/`max_size` window. The full
per-resource-type inventory of what varies and what stays flat, with the reason for each, is in
the [demand reference](reference/demand.md).

Capacity that autoscales in reality follows a **damped** curve at half the swing of request
volume, because providers absorb spikes and leave headroom. That applies to DynamoDB capacity,
an ECS service's task count and an EKS node group's size — they follow the shape of the demand
curve without its full amplitude.

Storage does not follow the working week: S3 bucket bytes and CloudWatch Logs retained bytes grow
by `storage_growth_pct_per_month` once per UTC day, with a small jitter, and shrink only when
retention or a delete says so. A monthly rate is turned into a daily compound one so a 30-day
month grows by roughly the declared percentage.

### Three blocks a day under `profile: none`, and reproducibility

With `cadence.profile: none` the multiplier is constant inside a demand block, and a UTC day has
at most three: midnight to the business-hours start, the business day itself, and the off-hours
block after it. So the curve is recomputed at most three times a day, and a resource gains at most
a couple of extra billing intervals per day rather than a new interval every hour. Rendered hours
stay piecewise flat, and `profile: none` reproduces the output of the pre-change demand curve byte
for byte. The default `business` cadence is described in the next subsection.

Noise is one draw per resource per UTC day (or per local day under the business cadence), a
stable hash of the scenario seed, the resource id and the date. Two resources therefore never
move together, and the same scenario and seed produce byte-identical output — the draws are
hashes, not state carried in a random generator. Each demand-driven re-pricing is recorded in
ground truth as a `state_change` record with `cause: "demand"` and the state repeated on both
sides, so per-event deltas still integrate to the hourly checkpoints. The daily and weekly rhythm
never becomes a ground-truth cost change or anomaly; scripted changes remain the only entries in
the manifest's `expected_cost_changes`.

### The `business` cadence

`cadence.profile: business` is the default. It runs the smooth, hourly-resolution, time-zone-aware
curve in `America/New_York` from `09:00` to `18:00` local time with two-hour ramps; `profile: none`
opts back to the three-block UTC curve. The business profile replaces the business-hours step, and
each UTC hour is evaluated at its midpoint converted into the cadence time zone, so daylight-saving
changes follow the local wall clock. The zone affects only when usage happens;
[all output stays UTC](OUTPUT_FORMAT_SPEC.md#timestamp-formats):

- During local `hours` the hours factor is `1.0`; outside it is `off_hours_factor`.
- `ramp_hours` eases between the two with a cosine curve over the hours before open and after
  close. `0` makes the transition a step. A ramp may not cross local midnight: `hours` must
  satisfy `start - ramp_hours >= 0` and `end + ramp_hours <= 24`.
- `weekend_factor` applies when the **local** date is Saturday or Sunday, and the noise draw is
  keyed by the **local** date.
- `business_hours_utc` is ignored. Storage still grows once a day and never shrinks, and damped
  capacities still follow the curve at half its swing.

The director re-evaluates the curve every hour under this profile, but records a billing change
only when the resulting value actually differs from the current one. Plateau and night hours
therefore add no interval splits; only hours on a ramp or at a day boundary do.

`--cadence business` on the CLI overrides `demand.cadence.profile` and also enables demand, so it
works on a scenario with `demand: {enabled: false}`; `--cadence none` switches back to the
three-block curve. In YAML, `demand.enabled: false` wins and bills flat usage whatever the cadence
profile, so `profile: business` with `demand.enabled: false` is valid and produces flat quantities.
See the [CLI reference](reference/cli.md) for the flag.

A resource-type override can opt out of an account's business cadence with
`overrides.<type>.cadence: none` (for batch jobs that run overnight, for example), opting that
type back to the three-block UTC curve. The business cadence multiplies whatever baseline a
scripted `update_*` or `invoke_functions` schedule sets, so a scenario that also hand-writes a
business-hours rhythm on a demand-owned attribute would show both layered. Don't write such a
schedule: the curve already applies the working week, and adding a schedule on top would apply the
cycle twice.

### Overrides, opt-out and `patterns`

`overrides` is keyed by the snake_case `resource_type` CURGen bills under — the same vocabulary
[`discount.services`](#discount) uses — and each entry takes a subset of the knobs above that
replaces the block's defaults for that one service family, e.g. a queue whose weekends are
milder than the account default. Only the resource types the curve can vary are accepted; an
unknown key is a load error rather than a silent no-op.

`demand: {enabled: false}` restores the previous flat behaviour exactly: every metered attribute
keeps whatever its create or update path gave it, and the run is byte-identical to one from
before this block existed. To keep demand on but return to the three-block UTC curve, set
`demand.cadence.profile: none`; `overrides.<type>.cadence: none` does the same for one resource
type. Either reproduces pre-change output byte for byte when no other demand setting moves.

It composes with `patterns` and with scripted `update_*` events. A scripted value becomes the new
baseline and the curve resumes from that level, so the two never compound on each other's result:
the script wins for the hour it fires, and the next block moves from where it left the attribute.
`patterns` compile into scripted events and behave the same way.

Don't put a business-hours schedule on an attribute the [demand reference](reference/demand.md)
lists as demand-driven. By default the business cadence already applies a working-week rhythm to
it, so a hand-written schedule would apply the rhythm twice. To get a stronger swing, use
`demand.overrides` instead of a schedule, for example a lower `off_hours_factor`. EC2 is different: `launch_instances` and
`terminate_instances` patterns are instance on/off automation in UTC wall-clock time that the
demand process never varies, so because the curve does not move EC2, those schedules may be
offset from the demand hours.

## Extended Support

RDS (MySQL and PostgreSQL only) and EKS can bill an Extended Support surcharge. CURGen holds no
support calendar, so it is off until a scenario turns it on: set `extended_support: true` on a
create event or an RDS baseline resource, and for RDS pick the pricing year with
`extended_support_tier` (`yr1_yr2`, the default, or `yr3`). The `update_rds_extended_support` and
`update_eks_cluster_extended_support` actions change either one later in a run.

The surcharge is its own line beside the usual ones: RDS bills it per vCPU-hour, doubled for
Multi-AZ, and stops it while the instance is stopped; EKS adds it per cluster-hour on top of the
standard cluster hour. Ground truth summarises it in
[`extended_support` records](OUTPUT_FORMAT_SPEC.md#2-ground-truth).
`teaching/extended_support.yaml` is the worked example. ElastiCache and OpenSearch Extended Support
are not modelled.

## Aurora clusters

`create_aurora_clusters` creates an Aurora MySQL or Aurora PostgreSQL cluster with a writer and
`reader_count` readers. Use it instead of `create_rds_instances`, which rejects Aurora engines.

```yaml
scripted_events:
  - hour: 0
    action: create_aurora_clusters
    db_cluster_identifier: orders
    engine: aurora-mysql
    db_instance_class: db.r6g.large
    reader_count: 1
    storage_gb: 500
    monthly_io_requests: 2000000000
  - hour: 336
    action: update_aurora_clusters
    selector: "db_cluster_identifier=orders"
    storage_type: aurora-iopt1
```

Storage, I/O and backup bill on the cluster's ARN. Each instance bills its own hours on its own
ARN. Instances are named `<cluster>-instance-<n>`, and the event's `tags` go on the cluster and
all of them.

- **Storage configuration.** `storage_type` takes the RDS API's values: `aurora` for Aurora
  Standard (the default) and `aurora-iopt1` for I/O-Optimized, which has higher instance and
  storage rates and no I/O charge. Changing it re-prices the cluster and every instance at the
  same hour. AWS allows one switch to I/O-Optimized
  [every 30 days](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/Aurora.Overview.StorageReliability.html),
  so a second one is refused; switching back is always allowed.
- **Serverless v2.** Set `average_acu` to the capacity an instance uses on average. It makes the
  instance class `db.serverless`. `update_aurora_instances` changes it later. One cluster can mix
  Serverless v2 and provisioned instances.
- **Readers.** `add_aurora_readers` and `remove_aurora_readers` select clusters, and `reader_count`
  says how many readers each one gains or loses (default 1). New readers copy the writer's class
  unless the event names one, and take the event's tags. The newest readers are removed first.
- **Stopping.** A [stopped cluster](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-cluster-stop-start.html)
  bills only storage and backup, refuses changes and deletion, and starts again by itself after
  seven days.
- **Deleting** a cluster deletes its instances too.

`teaching/aurora_clusters.yaml` is the worked example. Reserved Instances cannot cover Aurora;
see [Limitations](limitations.md#cost-model).

## `support`

An AWS Support plan fee. AWS bills support as a monthly plan charge rather than as usage, so a
scenario that declares one gains a single plan-fee line item per billing period in CUR 2.0 and one
`support_charge` record in ground truth. It is off by default: without this section nothing is
billed, and `plan: none` bills nothing either.

```yaml
support:
  plan: enterprise            # none | developer | business | enterprise_on_ramp | enterprise
  billing_account: "111111111111"  # optional; defaults to the payer / first account
  include_marketplace: false
  include_credits: false
```

| Plan | Product code | Basis | Minimum | Marginal rates |
|---|---|---|---|---|
| `developer` | `AWSSupportDeveloper` | Per account | $29 | 3% of all charges |
| `business` | `AWSSupportBusiness` | Per account | $100 | 10% to $10K, 7% to $80K, 5% to $250K, 3% above |
| `enterprise_on_ramp` | `AWSSupportEnterprise` | Payer family | $5,500 | 10% of all charges |
| `enterprise` | `AWSSupportEnterprise` | Payer family | $15,000 | 10% to $150K, 7% to $500K, 5% to $1M, 3% above |

The fee is the greater of the plan's monthly minimum and the marginal percentage of the period's
gross AWS charges. `billing_account` names the one account the charge is billed to; it defaults to
the account others name as their payer, or the first declared account when there is no single payer.
Developer and Business are computed from that account's own charges, while Enterprise On-Ramp and
Enterprise aggregate every account under the same payer: a member's spend counts towards the base
and the payer receives the charge.

The base is **gross**: taken before the scenario [`discount`](#discount), before credits, and
excluding support itself so the fee cannot compound. Marketplace spend is excluded unless
`include_marketplace: true`, because it is third-party spend, and credits reduce the base only with
`include_credits: true`. The fee is a monthly figure and is not prorated, so a partial first or last
month still pays a whole month's plan fee.

A declared discount nets the rendered support line like any other charge — the row keeps its gross
plan fee, a negative `EdpDiscount`/`PrivateRateDiscount` row offsets it, and its net columns are the
discounted amount (without a declared discount the net columns are null) — but the tier is chosen
from the undiscounted base, so the discount never moves the fee into a lower band. Support charges are outside the credit, refund and tax bases. FOCUS
renders one `Usage` row per billing period carrying the same fee.

In CUR 2.0 the row spans the whole calendar billing period, ending `23:59:59` on its last day,
with its operation columns blank. The column-by-column row shape is in
[AWS Support line items](OUTPUT_FORMAT_SPEC.md#aws-support-line-items).
`teaching/support_plans.yaml` is the worked example: an Enterprise plan across a payer family, with
a 5% EDP that nets the support line but not the fee base.

---

## `tagging_policy`

Real AWS estates rarely tag cleanly. `tagging_policy` makes the tags shown in CUR 2.0
`resource_tags` / `tags`, FOCUS `Tags`, and split-cost host tags a deterministic, messy projection
of each resource's canonical tags, without mutating the canonical tags themselves. Selectors and
`modify_tags` still see canonical tags. The block is optional: with no `tagging_policy`, output is
unchanged.

```yaml
tagging_policy:
  required_tags: [Environment, CostCenter, Owner, Application]  # cost-allocation keys
  default_tags: {ManagedBy: CURGen}                             # projection-only defaults
  untagged_share: 0.10              # [0, 1], default 0: share of resources with no customer tags
  missing_key_rate: 0.05            # [0, 1], default 0: chance a present required key is dropped
  key_variants:
    Environment: [env, Env]         # canonical key -> alternative spellings
  key_variant_share: 0.20           # [0, 1], default 0: chance a variant spelling is shown
  value_case_variant_share: 0.15    # [0, 1], default 0: chance a value changes case
  activation_days:
    Application: 7                  # >= 0: key appears from UTC midnight of start date + N days
```

| Key | Default | Effect |
|---|---|---|
| `required_tags` | `[]` | Cost-allocation keys ground truth records in `true_allocation` |
| `default_tags` | `{}` | Projection-only defaults for keys a resource lacks |
| `untagged_share` | `0.0` | Share in `[0, 1]` of resources whose projected customer tags are empty |
| `missing_key_rate` | `0.0` | Per-resource, per-required-key chance in `[0, 1]` a present key is dropped |
| `key_variants` | `{}` | Canonical key to alternative spellings |
| `key_variant_share` | `0.0` | Share in `[0, 1]` of present keys shown under a variant spelling |
| `value_case_variant_share` | `0.0` | Share in `[0, 1]` of present values shown in a different case |
| `activation_days` | `{}` | Required key to non-negative days after simulation start when it appears |

**Protected keys are never altered or dropped:** underscore-prefixed internal keys, `ecs-cluster`
and `Name`. Validation rejects protected keys in any policy field.

**Each resource's projection is deterministic**, seeded from the scenario seed, the `resource_id`
and the decision, independent of `world.random` and of iteration order. Adding or removing other
resources never changes this resource's projected tags.

The mechanisms are applied as follows:

- **`untagged_share`** — if drawn for a resource, all non-protected customer tags are removed
  (protected keys stay), and `default_tags` are not filled.
- **`missing_key_rate`** — applies only to required keys the resource canonically has; a dropped
  key is not re-added by `default_tags`. Non-required canonical tags are never dropped by this
  rate.
- **`default_tags`** — filled in the projection only for keys the resource lacks (skipping keys
  dropped above). Ground truth's `true_allocation` remains `null` for a key the resource never
  canonically had, so default-filled tags are told apart from real ones.
- **`key_variants` / `key_variant_share`** — for each present key that has variants, a
  deterministic draw chooses whether a variant spelling is shown, and a variant is picked
  deterministically. Variants cannot collide with any canonical key, each other or a protected
  key; canonical keys in `key_variants` cannot be protected. A non-zero `key_variant_share` with
  no `key_variants` is a load error.
- **`value_case_variant_share`** — each present non-protected value has that chance of being
  shown in a different case (lower, UPPER or Title, chosen deterministically among forms that
  actually differ). Values with no case-changing form are left unchanged.
- **`activation_days`** — keys must be in `required_tags` and values must be `>= 0`. A key is
  absent from output rows strictly before the UTC-midnight boundary of (simulation start date + N
  days) and present from that boundary onward, with the interval ledger split at the boundary so
  rows before and after differ. Before activation a default for that key is also hidden. No RNG is
  involved. Random mid-life tag churn beyond activation dates is out of scope.

**Tag ground truth.** When ground truth is enabled and `tagging_policy` is declared,
`GroundTruthObserver.finalize()` writes `ground_truth/tag_truth.json`: the echoed policy and one
entry per resource (sorted by `resource_id`) with `canonical_tags`, `true_allocation` (each required
key's canonical value or `null`), the `projected` details and `activation` timestamps. Compare a
tool's allocation against `true_allocation` and use `projected` to understand why the bill's tags
differed. The schema is in [Tag truth](OUTPUT_FORMAT_SPEC.md#tag-truth-tag_truthjson). The JSONL
stream (`ground_truth_*.jsonl`) is unchanged, and `--no-ground-truth` (or
`output.ground_truth_enabled: false`) means no observer runs, so no `tag_truth.json` is written.

Validation rejects any of: an extra key in the block; a share or rate outside `[0, 1]`; a
negative `activation_days`; an `activation_days` key that is not in `required_tags`; a protected
key in any policy field; a variant colliding with a canonical key, another variant or a protected
key; and a non-zero `key_variant_share` with an empty `key_variants`.

---

## `cost_categories`

[AWS Cost Categories](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/manage-cost-categories.html)
group charges by rules instead of by tags alone, so they can also label what no tag reaches: tax,
credits, fees and untagged usage. Each entry is one category with an ordered list of rules. As in
AWS, the **first rule that matches** sets the value.

```yaml
cost_categories:
  - name: "Team"
    default_value: "Shared"              # omit it to leave unmatched line items unlabelled
    rules:
      - value: "Web"
        conditions:
          - {dimension: tag, key: "app", values: ["storefront", "cdn"]}
      - value: "AI"
        match: any                       # default is all
        conditions:
          - {dimension: account, operator: starts_with, values: ["AI"]}
          - {dimension: service_code, values: ["AmazonBedrock"]}

  - name: "Owner"
    rules:
      - {inherit_from: tag, key: "owner"}   # the tag's own value
      - {inherit_from: account}             # otherwise the account's name
```

A rule is one of two kinds:

- **`value` with `conditions`** assigns the value when `all` of the conditions hold, or `any` of
  them with `match: any`.
- **`inherit_from`** takes the value from the line item: the value of the tag named by `key`, or
  the `account` name. A line item without the tag goes on to the next rule.

A condition names a `dimension`, an `operator` (default `is`) and `values`, any one of which
satisfies it:

| `dimension` | Compares |
|---|---|
| `account` | The usage account: its ID for `is` and `is_not`, its name for the other operators |
| `tag` | The resource tag named by `key`, spelled as in the scenario |
| `cost_category` | The value of the category named by `key`, declared before or after this one |
| `charge_type` | `line_item_line_item_type`, for example `Tax` or `SavingsPlanRecurringFee` |
| `service_code` | `line_item_product_code`, for example `AmazonEC2` |
| `usage_type` | `line_item_usage_type`, for example `BoxUsage:m5.large` |
| `region` | `product_region_code`, for example `us-east-1`. Rows without one, such as CloudFront's, match no region |
| `billing_entity` | `AWS` or `AWS Marketplace` |

`is` and `is_not` work on every dimension. `contains`, `starts_with` and `ends_with` are
case-sensitive and work on `account`, `tag`, `cost_category` and `usage_type`. `absent` takes no
values and works on `tag`. `is_not` also holds for a line item that has no such tag or category.

Names and values have 1 to 50 letters, digits, spaces, hyphens or underscores, as in AWS. A scenario
fails to load if a rule names an account, region, charge type or category that does not exist, if
two categories share a name, or if categories refer to each other in a circle.

Categories change no cost and draw nothing from the random seed. Where they appear is in
[Cost categories](OUTPUT_FORMAT_SPEC.md#cost-categories), and what is not modelled in
[Limitations](limitations.md#cost-model). `teaching/cost_categories.yaml` is a runnable example.

---

## `output`

```yaml
output:
  ground_truth_enabled: true    # on by default; the bullets below cover every key
```

- **`ground_truth_enabled`** — set `false` to skip the ground-truth JSONL entirely, which also
  skips the per-hour re-pricing of every resource and saves roughly 27% of runtime. CUR output
  is unaffected. `--no-ground-truth` / `--ground-truth` override this either way.
- **`cur.aggregation_enabled`** (default `false`) and **`cur.hourly_window_days`** (default 7):
  when enabled, usage before the last `hourly_window_days` days of the run is rolled up to daily
  rows. `--fidelity` overrides `aggregation_enabled` either way. Only the `scale/` scenarios turn
  it on, because the archetype and teaching scenarios are for hour-by-hour anomaly detection.
  The rules are in [OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md#daily-aggregation).
- **`cur.granularity`** (default `hourly`) — `hourly` or `daily` for every CUR 2.0 row. `daily`
  rolls every hourly row up to its UTC day in every period, including commitment-covered and
  split cost allocation rows, and wins over `cur.aggregation_enabled` (`hourly_window_days` then
  has no effect). One-off and longer rows pass through unchanged. `--cur-granularity` overrides
  it. The rules are in
  [OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md#uniform-daily-output).
- **`cur.compression`** — the Parquet codec for the CUR 2.0 data files (default `zstd`), and the
  chosen codec appears in each data file's name: `curgen-cur2-00001.<codec>.parquet`. `zstd` is
  the benchmark-chosen default — smallest here, and as fast to scan as `snappy`. `snappy` is for
  consumer tooling that expects AWS's codec or globs `*.snappy.parquet`; it writes faster but is
  several times larger, so it is a compatibility choice rather than a size one — the
  [measurement](benchmarks.md#snappy-vs-zstd-measured-2026-12-10) has the figures. FOCUS files
  have their own setting, `focus.compression`.
- **`focus_enabled`** (default `false`) — write FOCUS Parquet under `focus/` as well. `--focus` /
  `--no-focus` override it. FOCUS is rendered from the same ledger as CUR, so turning it on never
  changes a CUR byte.
- **`focus_versions`** (default `["1.5"]`) — FOCUS spec versions to write, in canonical order.
  `--focus-version` sets the list from the command line and implies `--focus`.
- **`focus_granularity`** (default `hourly`) — `hourly` or `daily`. `daily` rolls every one-hour
  charge period up to its UTC day; one-off and longer rows are unchanged. It is independent of
  `cur.aggregation_enabled`: neither setting changes the other's output. `--focus-granularity`
  overrides it and implies `--focus`.
- **`focus.compression`** (default `zstd`) — the Parquet codec for the FOCUS data files, with the
  same choices and trade-offs as `cur.compression`. The codec appears in each file's name:
  `curgen-focus-v1_5.<codec>.parquet`. The two settings are independent, so set both to give a
  run one codec throughout. It does not turn FOCUS output on.
- **`split_cost_allocation`** (default `false`) — write CUR 2.0 split cost allocation rows for
  container hosts: one zero-cost `AmazonEKS` row per pod per vCPU and GB hour on an EKS node
  group, and one zero-cost `AmazonECS` row per task per vCPU and GB hour on an EC2 instance whose
  `ecs-cluster` tag names a cluster running an EC2-launch service. The `split_line_item_*` columns
  are filled on those rows and stay null everywhere else. FOCUS output replaces each host charge with
  one row per pod or task, plus one for unused capacity. Costs and ground truth are
  unchanged; `--split-cost-allocation` turns it on for a run and `--no-split-cost-allocation`
  forces it off.
- **`cur.restated_bill`** (opt-in; `enabled` defaults to `false`) — replay each billing period as
  dated restated versions in the create-new delivery layout, with late-arriving rows, empty invoice
  IDs until the final version and a latest-pointer manifest. `--restated-bill` turns it on for a
  run, `--no-restated-bill` forces it off, and the CLI flags override `enabled` only. The behavior
  is in [OUTPUT_FORMAT_SPEC.md](OUTPUT_FORMAT_SPEC.md#restated-bill-opt-in).
  - **`enabled`** (default `false`) — whether restated bill deliveries are written;
    `--restated-bill` / `--no-restated-bill` override it.
  - **`snapshot_interval_hours`** (default `24`, range 1–744) — hours between intra-period
    snapshots, counted from `max(period_start, sim_start)`; snapshots are strictly after that start
    and none are written before simulation start. YAML only.
  - **`late_arrival_lag_hours`** (default `6`, range 0–8760) — hours a row lags its usage end
    before it appears in a snapshot. YAML only.
  - **`service_lag_hours`** (default `{}`) — map of `line_item_product_code` to a lag in hours
    (0–8760), overriding `late_arrival_lag_hours` for that product code. YAML only.
  - **`post_close_days`** (default `3`, range 0–14) — days after the period closes that the final
    snapshot is taken. YAML only.

Every `output:` key now takes effect.

---

## Validation errors you may hit

Everything below fails when the scenario **loads**, before any simulation, with a message naming
the offending path:

- unknown top-level key, unknown `action`, unknown selector key (with a did-you-mean suggestion,
  and `service` → `resource_type` as an alias hint)
- an unknown key under `baseline:`, an unrecognised pattern `schedule`, and an unknown `action`
  inside a `patterns` or `anomalies` entry
- scripted events out of chronological order, or at/past `duration_hours`
- account id not 12 digits; payer not in the accounts list; self-payer; chained payer hierarchy
- invalid region prefix; `duration_hours` outside 1–8760; empty accounts list
- invalid baseline `service` or `waste.type`; invalid anomaly `severity`
- `rate_per_day` negative or reversed; instance-type weights not summing to ~1.0
- a credit or refund with a duplicate name or a date outside the run; a credit, refund or tax
  entry naming an undeclared account; a credit expiry at or before its start; a tax rate outside
  (0, 1)
- a `discount.services` key that is not a service CURGen bills for, or a discount rate outside
  `0 <= rate < 100`
- a `demand.business_hours_utc` window (on the block or an override) that does not satisfy
  `0 <= start < end <= 24`, or a knob outside its allowed range
- a `demand.seasonality.profile` that is not `none`, `retail` or `b2b`; a
  `demand.seasonality.monthly` list that is not exactly twelve positive values; or a
  `trend_pct_per_month`, `month_end_factor` or seasonality `amplitude` outside its allowed range
- a `demand.cadence.timezone` that is not a valid IANA name, malformed or reversed
  `demand.cadence.hours`, or `demand.cadence.ramp_hours` that would cross local midnight
- a `demand.overrides` key that is not a resource type the demand curve can vary
- a `support.billing_account` that is not a declared account id
- a `tagging_policy` with an extra key, a share or rate outside `[0, 1]`, a negative
  `activation_days`, a protected key, a colliding key variant, an activation key not in
  `required_tags`, or a non-zero `key_variant_share` with no `key_variants`
- a `cost_categories` entry with a duplicate name, a name or value AWS would not accept, a rule
  with neither conditions nor `inherit_from`, an operator its dimension does not take, a reference
  to an undeclared account or category, or a circular reference
- an `iam_principal` that is not the ARN of an IAM user, role or assumed-role session
- a `restated_bill` setting out of range: `snapshot_interval_hours` outside 1–744, a
  `late_arrival_lag_hours` or `service_lag_hours` value outside 0–8760, `post_close_days` outside
  0–14, or an unknown key under `restated_bill`
- credits, refunds or tax in a run whose `start_date` is not on the hour

Validate early and often with `--dry-run`, which loads and compiles the whole scenario without
simulating.

---

## Shipped scenarios

To write your own, start with `scenarios/templates/`, described in
[Start from a template](guides/running-scenarios.md#start-from-a-template), or with
`scenarios/presets/`, the ready-made companies listed in the [preset table](reference/presets.md). The files
below each demonstrate one feature. `scenarios/scale/` holds internal performance benchmarks,
not examples.

| Scenario | Demonstrates |
|----------|--------------|
| `teaching/cost_change_detection.yaml` | 5 scripted cost changes over 3 days; the golden-dataset source |
| `teaching/baseline_example.yaml` | Pre-existing resources with no creation event to attribute to |
| `teaching/attribution_shift.yaml` | Traffic moving between services at constant total cost |
| `teaching/cost_spike_scenarios.yaml` | Several spike shapes for threshold detectors |
| `teaching/short_lived_resources.yaml` | Resources that live and die within hours |
| `teaching/simple_lifecycle.yaml` | The simplest possible launch/terminate case |
| `teaching/ec2_ebs_lifecycle.yaml` | EC2 and EBS together, with mid-life volume resizing |
| `teaching/aurora_clusters.yaml` | Aurora readers, Serverless v2, and a switch to I/O-Optimized |
| `teaching/ebs_snapshots.yaml` | Full and incremental EBS snapshots, the archive tier with a temporary restore and an early delete, and a snapshot that outlives its volume |
| `teaching/full_lifecycle_test.yaml` | Stop → change instance type → start |
| `teaching/stochastic_ec2.yaml`, `stochastic_simple.yaml` | Seeded churn |
| `teaching/multi_account_simple.yaml` | Several accounts in one bill |
| `teaching/consolidated_billing.yaml` | Payer/member hierarchy, 1 payer and 3 members |
| `teaching/multi_region.yaml` | Two regions at their different real published rates |
| `teaching/inter_az_traffic.yaml` | A traffic flow between two Availability Zones, billed on both sides |
| `teaching/inter_region_traffic.yaml` | Three flows between regions at three different pair rates, charged to the sending side only |
| `teaching/vpc_networking.yaml` | Idle and in-use public IPv4 addresses, interface endpoints, and a Transit Gateway shared by three accounts that each pay for their own VPC, with a labelled idle-address anomaly |
| `teaching/volume_tiers.yaml` | API Gateway, CloudFront and S3 usage passing monthly volume tiers across two accounts and a month boundary, plus an AWS managed KMS key |
| `teaching/s3_storage_classes.yaml` | S3 storage passing a volume tier, Intelligent-Tiering access tiers, a lifecycle transition, an early delete, and a labelled retrieval spike on a cold archive |
| `teaching/cloudwatch_metric_spike.yaml` | CloudWatch metrics, alarms, dashboards and API requests in two accounts, with a labelled anomaly: a new dimension turns 400 custom metrics into 250,000 for three days |
| `teaching/reserved_instances.yaml` | Regional and zonal EC2 RIs, an upfront `Fee`, monthly `RIFee`, and expiry |
| `teaching/convertible_exchange.yaml` | A convertible RI exchanged after its workload changed instance type, with a true-up, then merged with a second one |
| `teaching/capacity_reservations.yaml` | A capacity reservation partly used, full, idle, resized and cancelled, with a regional RI covering unused capacity |
| `teaching/sagemaker_instance_hours.yaml` | A busy and an idle SageMaker endpoint, a forgotten notebook instance, and nightly processing, training and batch transform jobs, then a clean-up |
| `teaching/dynamodb_reserved_capacity.yaml` | Reserved read and write capacity shared across a payer family, with a mid-run purchase and unused units |
| `teaching/dynamodb_table_classes.yaml` | The same DynamoDB workloads in the Standard and Standard-IA table classes, beside a reservation that covers only the Standard ones |
| `teaching/savings_plans.yaml` | EC2 Instance and Compute SPs, covered/negation pairs, a finite hourly commitment |
| `teaching/consolidated_commitments.yaml` | RI and SP sharing across a payer hierarchy |
| `teaching/marketplace.yaml` | Hourly and monthly AWS Marketplace subscriptions that a Savings Plan never covers, across a month boundary |
| `teaching/billing_adjustments.yaml` | Two credits (filtered, expiring, carried across a month), a refund, and AWS plus Marketplace tax |
| `teaching/extended_support.yaml` | RDS MySQL 5.7 and PostgreSQL 11 and an EKS cluster on Extended Support beside standard-support peers, across a month boundary |
| `teaching/edp_discount.yaml` | An EDP discount with a per-service override, applied to usage and a Savings Plan fee but not to Marketplace |
| `teaching/spot_instances.yaml` | On-demand baseline with a Savings Plan, a Spot fleet with daily price variation, and an interruption plus replacement launch |
| `teaching/commitment_anomalies.yaml` | Three labelled commitment anomalies: RI expiry, underutilised RI after rightsizing, instance-family drift missing an EC2 Instance SP |
| `teaching/athena_queries.yaml` | Athena workgroups billed per TB, a move onto a capacity reservation and back, and a labelled runaway scan |
| `teaching/glue_etl.yaml` | Scheduled Glue jobs and a crawler that bill only while they run, a move to Flex, the Data Catalog, and a labelled schedule mistake |
| `teaching/support_plans.yaml` | Enterprise support on a payer family, with a 5% EDP that nets the support line but not the fee base |
| `teaching/cost_categories.yaml` | Four cost categories over usage, a Savings Plan, a credit and tax, plus Bedrock callers and internet transfer endpoints |
| `archetypes/saas_startup.yaml` | Baseline + waste + patterns + anomalies + stochastic, all together |
| `archetypes/mid_size_saas.yaml` | The same, wider service mix |
| `scale/1k_resources.yaml` | Fastest non-trivial smoke test |
| `scale/10k_resources.yaml` | Medium scale; also the `--no-ground-truth` benchmark |
| `scale/50k_resources.yaml`, `scale/100k_resources.yaml` | Performance and enterprise scale |
| `scale/large_multi_service.yaml` | Every service except Bedrock, Athena and Glue in one run |
| `production_realistic_full.yaml` | Every supported service except Bedrock, Athena and Glue at once |

`archetypes/saas_startup.yaml` is the one to read if you want to see every section in context.