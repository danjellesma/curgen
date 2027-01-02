# Changelog

All notable changes to CURGen are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- **S3 retrieval, early deletion, Intelligent-Tiering and lifecycle transitions**
  ([#208](https://github.com/danjellesma/curgen/issues/208)). New optional
  [S3 settings](docs/scenarios.md#s3-storage-classes) bill what AWS charges beyond stored GB, in
  CUR 2.0, FOCUS and ground truth.
  - `retrieval_gb` and `retrieval_speed` bill reads from the cold classes.
  - `access_tiers` divides an Intelligent-Tiering bucket between its access tiers, and
    `object_count` bills its monitoring fee.
  - The `transition_s3_buckets` action moves a bucket to another class and bills one request per
    object. `update_s3_bucket_access` changes retrieval and access tiers during a run.
  - Data that leaves a class before its minimum storage duration is billed for the rest of it. This
    applies to existing scenarios that create a bucket in such a class and delete, shrink or move
    it during the run.
  - Ground truth records transitions and early deletion as `one_time_charge`.
  - `teaching/s3_storage_classes.yaml` shows all of them, with a labelled retrieval-spike anomaly.
- **Amazon SageMaker instance hours** ([#207](https://github.com/danjellesma/curgen/issues/207)).
  Scenarios can [create](docs/scenarios.md#sagemaker) real-time endpoints that bill until they are
  deleted, notebook instances that stop and start, and training, processing and batch transform jobs
  that run for a set time. They bill under `AmazonSageMaker` in CUR 2.0, FOCUS and ground truth.
  - Endpoints and notebook instances can be baseline resources. Two new waste types,
    `idle_sagemaker_endpoint` and `forgotten_sagemaker_notebook`, add ones nobody uses.
  - `teaching/sagemaker_instance_hours.yaml` shows all of them.
- **Amazon Athena** ([#209](https://github.com/danjellesma/curgen/issues/209)). Scenarios create,
  update and delete [workgroups and capacity reservations](docs/scenarios.md#athena). Workgroups
  bill the data their queries scan, and reservations bill their DPUs for every hour they are active,
  in CUR 2.0, FOCUS and ground truth. `teaching/athena_queries.yaml` shows both, with a labelled
  runaway scan.
- **AWS Glue** ([#210](https://github.com/danjellesma/curgen/issues/210)). Scenarios create, update
  and delete [Spark jobs, crawlers and the Data Catalog](docs/scenarios.md#glue). Standard and Flex
  jobs and crawlers run on a declared schedule and bill DPU-hours only in the hours they run. The
  catalog bills its stored objects and requests. All three appear in CUR 2.0, FOCUS and ground
  truth. `teaching/glue_etl.yaml` shows them, with a labelled schedule mistake.
- **Amazon VPC: public IPv4 addresses, interface endpoints and Transit Gateway**
  ([#203](https://github.com/danjellesma/curgen/issues/203)). Scenarios
  [script them](docs/scenarios.md#amazon-vpc-networking), and they bill as `AmazonVPC` in CUR 2.0,
  FOCUS and ground truth. An address can be in use or idle and change between the two, an endpoint
  bills per Availability Zone with monthly volume tiers on its data, and a Transit Gateway shared
  across accounts bills each attachment to the account of its VPC. `idle_public_ipv4` is a new
  baseline waste type. Nothing is added to existing scenarios: an EC2 instance, load balancer or
  NAT gateway gets no address of its own. `teaching/vpc_networking.yaml` shows all three.
- **Aurora MySQL and Aurora PostgreSQL clusters**
  ([#204](https://github.com/danjellesma/curgen/issues/204)).
  [New actions](docs/scenarios.md#aurora-clusters) create, stop, start, update and delete a
  cluster, add and remove its readers, and switch it between Aurora Standard and I/O-Optimized.
  Storage, I/O and backup bill on the cluster's ARN; instance hours and Serverless v2 capacity
  bill on each instance's. `teaching/aurora_clusters.yaml` shows them.
- **EBS snapshots** ([#205](https://github.com/danjellesma/curgen/issues/205)). Scenarios
  [take, archive, restore and delete them](docs/scenarios.md#ebs-snapshots) with four new actions.
  Snapshots bill for the data they store, outlive a deleted volume, and carry the archive tier's
  retrieval charge and 90-day minimum in CUR 2.0, FOCUS and ground truth. The `ebs_snapshot`
  baseline service, the `orphaned_snapshots` waste type and `teaching/ebs_snapshots.yaml` are new
  too. Existing scenarios are unchanged.
- **CloudWatch custom metrics, alarms, dashboards and API requests**
  ([#206](https://github.com/danjellesma/curgen/issues/206)). Nine new actions
  [create, update and delete them](docs/scenarios.md#cloudwatch-metrics-alarms-and-dashboards) in
  CUR 2.0, FOCUS and ground truth, with AWS's monthly volume tiers for custom metrics.
  `teaching/cloudwatch_metric_spike.yaml` has a labelled high-cardinality metric spike. Existing
  scenarios are unchanged.
- **EC2 On-Demand Capacity Reservations**
  ([#19](https://github.com/danjellesma/curgen/issues/19)). Scenarios
  [declare or script them](docs/scenarios.md#capacity-reservations). Matching instances fill them,
  and the rest bills as unused capacity in CUR 2.0, FOCUS and ground truth, where regional Reserved
  Instances and Savings Plans can cover it.
- **Convertible Reserved Instance exchanges**
  ([#19](https://github.com/danjellesma/curgen/issues/19)). The
  [`exchange_reservation`](docs/scenarios.md#exchanging-convertible-reserved-instances) action
  works out the new count by remaining value and charges the true-up. Ground truth records each
  exchange with both sides' value.
- **DynamoDB reserved capacity** ([#19](https://github.com/danjellesma/curgen/issues/19)). A
  `reserved_instance` with [`service: dynamodb`](docs/scenarios.md#dynamodb-reserved-capacity)
  covers provisioned Standard tables at AWS's published rates.
- Four teaching scenarios: `capacity_reservations`, `convertible_exchange`,
  `dynamodb_reserved_capacity` and `dynamodb_table_classes`.
- **Cost categories, Bedrock callers and internet transfer endpoints in CUR 2.0**
  ([#26](https://github.com/danjellesma/curgen/issues/26)). Costs and FOCUS
  are unchanged, and existing scenarios keep the same rows.
  - A scenario's new [`cost_categories`](docs/scenarios.md#cost_categories) section declares AWS
    Cost Categories: ordered rules, default values, inherited values and rules on other categories.
    They fill `cost_category` and add `costCategory/<name>` to `tags` on every line item, including
    tax, credits and commitment fees.
  - `iam_principal` on `create_bedrock_endpoints` and `update_bedrock_endpoints` fills
    `line_item_iam_principal`, and ground truth records each change of caller.
  - S3 and CloudFront internet transfer rows now fill `product_from_*` and `product_to_*`, as
    inter-AZ and inter-region rows already did.
  - `teaching/cost_categories.yaml` shows all three. The columns that stay blank, and why, are
    listed in [Limitations](docs/limitations.md#out-of-scope-columns).
- **FOCUS 1.2, as AWS exports it.** `--focus-version 1.2` writes the published schema of AWS Data
  Exports' `FOCUS_1_2_AWS` table: its `x_` columns, doubles and maps, and unsplit host charges. The
  default stays 1.5, and 1.4 and 1.5 files are unchanged. Values AWS does not document are listed
  as [assumptions](docs/OUTPUT_FORMAT_SPEC.md#focus-12-the-aws-export-table).
- **`output.focus.compression` selects the FOCUS Parquet codec**
  ([#43](https://github.com/danjellesma/curgen/issues/43)), with the same choices as
  `output.cur.compression` and the same default, `zstd`. `manifest.json` records it when the run
  writes FOCUS.

### Changed

- **S3 storage is billed at AWS's monthly volume tiers**
  ([#208](https://github.com/danjellesma/curgen/issues/208)). `STANDARD` and Intelligent-Tiering's
  Frequent Access storage get the later tiers' lower rates once a month's storage, added up across
  accounts, passes the first tier. Scenarios that store less than that are unchanged.
- **Breaking: CloudFront rows name their edge geography instead of an AWS Region**
  ([#177](https://github.com/danjellesma/curgen/issues/177)), as AWS's price list does, whatever the
  region of the distribution's account. Costs, row counts and ground truth are unchanged; update
  queries and cost category rules that find CloudFront by region.
  - CUR 2.0 has no region code on these rows. Request rows have `product_location` `Europe`, for
    example, and `product_location_type` `AWS Edge Location`. Data transfer rows leave both blank
    and have the `transfer_type` `CloudFront Outbound`.
  - FOCUS `RegionName` is the geography, and `RegionId` the region code
    [AWS's export uses for it](docs/OUTPUT_FORMAT_SPEC.md#cloudfront-edge-geographies), such as
    `eu-west-1` for Europe. `SkuPriceId` changes where that is not the account's region.
- The `data-platform` preset queries its data lake with Athena (three workgroups, about
  $520 a month) and prepares it with Glue (four scheduled jobs, a crawler and a Data Catalog, about
  $1,000 a month).
- An `aurora-*` engine on a plain RDS instance, or on an RDS Reserved Instance, is now an error
  when the scenario loads. Both used to run on default prices that are not Aurora's.
- **Breaking: FOCUS fee, tax and adjustment rows match CUR 2.0's region and charge period**
  ([#169](https://github.com/danjellesma/curgen/issues/169)). Costs, row counts, CUR 2.0 and ground
  truth are unchanged; queries that filter these rows by region or period may need updating.
  - A Savings Plan's recurring fee and unused commitment have `RegionId` `global` and `RegionName`
    `Any`. Compute plans had no region and EC2 Instance plans had their own.
  - A monthly Marketplace fee has no region and runs from the charge to the start of the next
    month. Its `SkuPriceId` changes, because it no longer depends on a region.
  - Tax, refund and AWS Support rows span the whole calendar billing period, and an upfront
    reservation fee covers its whole term.
  - `ChargeDescription` leaves out the region when a charge has none, instead of saying
    `Unknown Region`.
- **Breaking: CUR 2.0 Reserved Instance and Savings Plan rows changed.** Costs per billing period,
  account and line item type are unchanged; row counts and queries on these columns may need
  updating.
  - `SavingsPlanNegation` is aggregated to one row per hour (per day in a daily rollup), account,
    plan, SKU, Availability Zone and rate, with no resource ID or tags. It no longer pairs one to
    one with `SavingsPlanCoveredUsage`.
  - The upfront reservation `Fee` is a `Purchase` with its own invoice ID (also on the FOCUS
    purchase row), spans the whole term, carries the reservation count and term hours, and leaves
    rates and pricing strings blank. `RIFee` ends at 23:59:59 and is marked `Original`.
  - Commitment start and end times carry milliseconds and end one second before the term does.
    `DiscountedUsage` leaves them blank and takes AWS's `... reserved instance applied`
    description.
  - Savings Plan usage rows leave the `pricing_*` purchase columns blank, Compute plans report
    `savings_plan_region` `Any`, `SavingsPlanRecurringFee` carries AWS's global product columns,
    and `reservation_subscription_id` is blank outside reservation rows.
  - RDS reservation ARNs are `...:ri:<id>` and OpenSearch's use the `es` service, in CUR 2.0,
    FOCUS and ground truth.
  - A restated bill still shows `Purchase` rows from one hour after their usage start (plus the
    arrival lag), not after their longer interval ends.
- **Breaking: CUR 2.0 adjustment, Support, Marketplace-fee and invoice conventions changed.** Costs,
  totals, row counts, non-adjustment FOCUS rows and ground truth are unchanged; queries on these
  columns may need updating.
  - Tax and refund rows span the whole calendar billing period. Credits and refunds bill usage
    amount `0` and `pricing_term` `OnDemand`; tax rows leave rates, pricing strings and flat
    product columns blank, keep only `product_name` in the `product` map, and describe themselves
    as `Tax for product code <line_item_product_code>`. Credits and refunds leave rate identifiers
    blank and no adjustment row carries a resource ID (a scenario's refund `resource_id` is still
    validated and kept in FOCUS and ground truth).
  - The AWS Support `Usage` row spans the whole calendar month ending at `23:59:59` on its last
    day, with `line_item_operation` and `product_operation` blank; its discount row shares the
    interval.
  - Marketplace monthly `Fee` rows are `Purchase` rows with usage amount `0`, unit `Months`, blank
    rates and rate code, `pricing_public_on_demand_cost` `0`, blank region/location/servicecode/
    usagetype/family product columns (the `product` map keeps `product_name`), and an interval
    from the charge to the next calendar month start. Hourly Marketplace usage is unchanged.
  - Invoices are per billing period, bill type, billing entity and seller: refunds, Marketplace
    usage, Marketplace fees and Marketplace tax each get their own stable 10-digit invoice ID in
    CUR 2.0 and FOCUS, while the plain monthly AWS bill keeps its ID and `InvoiceDetailId` stays
    unique.
  - `split_line_item_net_split_cost` and `split_line_item_net_unused_cost` are null unless the
    scenario declares a `discount`, like every other `*_net_*` column.
- **Breaking: CUR 2.0 column conventions, identifiers, timestamps and manifests changed.** Costs,
  row counts, FOCUS output (apart from its invoice ID) and ground truth are unchanged; saved
  queries, schema assertions, timestamp parsing and manifest readers may need updating.
  - Columns are in alphabetical order and `product_instanceSKU` is renamed `product_instancesku`.
  - Timestamps are Parquet `INT64` microsecond timestamps with no timezone annotation, holding the
    UTC wall-clock value; FOCUS timestamps remain timezone-aware UTC.
  - The 36 columns marked `nullable: false` in `schemas/cur2_columns.json` are non-nullable:
    inapplicable numbers are `0.0`, the five reservation strings are `""` when blank. Every other
    string column writes blank as null, and every map column is an empty map rather than null.
  - `product_instancesku` and `product_pricing_unit` are null on every row and out of scope.
  - Every `line_item_net_*`, `reservation_net_*` and `savings_plan_net_*` column is null unless
    the scenario declares a `discount`; with one they behave as before.
  - `pricing_rate_code` is `<product_sku>.<offer term code>.<rate code>` (16.10.10 characters of
    `[A-Z0-9]`; `JRTCKXETXF` for `OnDemand`) and `pricing_rate_id` is a 12-digit number with no
    leading zero. `bill_invoice_id` is a 10-digit number with no leading zero derived from the seed
    and billing period; FOCUS `InvoiceId` uses the same value.
  - `bill_invoicing_entity` is `Amazon Web Services, Inc.` on every row.
  - The per-period `curgen-cur2-Manifest.json` has exactly `executionId` (UUID), `exportArn`,
    `columns` (`string`, `double`, `timestamp` or `map`), `dataFiles` (full
    `s3://curgen-example-bucket/curgen-cur2/...` URIs), `additionalOutputFiles` and
    `additionalInfo` (`{"rowCount": n}`); there is no `billingPeriod` key. Restated-bill manifests
    have the same keys plus `snapshotTime`, `final` and `invoiced` and execution-folder URI paths.
- **Breaking: CUR 2.0 pricing terms, Spot rows and two resource ID formats changed**
  ([#160](https://github.com/danjellesma/curgen/issues/160)). Demand variation is seeded by the
  resource ID, so load balancer capacity units and DynamoDB usage shift slightly in runs that use
  it. Other usage costs are unchanged.
  - `pricing_term` is `OnDemand`, `Reserved` or `Spot`, never `On-Demand` or `SavingsPlan`. Savings
    Plan covered usage and negation are `OnDemand`; the plan's fees are `Reserved`.
  - EC2 Spot rows have a null unblended, blended and net rate. Divide cost by usage amount for the
    hourly price. The `product` map gains `marketoption`, and `equivalentondemandsku` on Spot rows.
  - DynamoDB tables and load balancers are identified by ARN, in CUR 2.0, FOCUS and ground truth.
- **Breaking: the CUR 2.0 `SavingsPlanUpfrontFee` description uses AWS's wording**
  ([#170](https://github.com/danjellesma/curgen/issues/170)). It now says `Savings Plans` and ends
  with an eight-digit plan ID, such as `USD $43.80 one-time fee for 1 year All Upfront Compute
  Savings Plans ID: 70352035`. An EC2 Instance plan reads `... for 3-year Partial Upfront us-east-2
  T3 Instance Type EC2 Savings Plans ID: 12355516`. Update queries that match the old text. Costs
  and every other column are unchanged.
- **Breaking: FOCUS data files name their codec**, as CUR 2.0 files do. A default run now writes
  `curgen-focus-v1_5.zstd.parquet` instead of `curgen-focus-v1_5.parquet`; its contents are
  unchanged. Update anything that pins the old name, or read the paths from `focus_files` in
  `manifest.json`. `curgen query` still reads runs written with the old names.
- **FOCUS output is much faster to write.** Each value is computed once per billed line item instead
  of once per hour, and worker threads now speed FOCUS up instead of slowing it down. With `--focus`,
  `scale/10k_resources` takes about 20 s instead of 70 s, and `scale/large_multi_service` about 17 s
  instead of 43 s. Runs with Reserved Instances or Savings Plans render their FOCUS rows as before.
  Output is unchanged.
- **CUR 2.0 rendering needs less memory on dense bills**
  ([#163](https://github.com/danjellesma/curgen/issues/163)). Charge identities are prepared for
  about one 65,536-row chunk at a time instead of a whole row group. `scale/10k_resources` peaks
  near 1.9 GiB instead of 2.2 GiB by default, and near 2.1 GiB instead of 2.7 GiB with
  `--fidelity full`. Output is unchanged. The 10K memory test now runs hourly throughout, because
  the scenario's three hourly days were too few rows for it to notice a render that had stopped
  streaming; its ceiling is 2.75 GiB.

- **Bundled prices come from AWS's offers up to December 30, 2026** (schema 2.10.0). No existing
  price changed. New are newer EC2 instance types, and rates for S3 volume tiers, retrieval, early
  delete, Intelligent-Tiering and lifecycle transitions, SageMaker, Athena, Glue, Amazon VPC,
  Aurora, EBS snapshots, and CloudWatch metrics, alarms, dashboards and API requests.
- **Claude 3 Haiku is no longer in the bundled prices**, because AWS stopped publishing its output
  rate. A scenario that uses it falls back to a default rate and reports a pricing fallback. The
  `ai-app` preset's evaluation endpoint uses Claude Haiku 5.5 instead.

### Fixed

- **FOCUS 1.2 reports AWS usage types in `SkuMeter`**
  ([#179](https://github.com/danjellesma/curgen/issues/179)). Queries can now filter on the
  same usage types as CUR 2.0, including Savings Plan fees. Costs are unchanged. FOCUS 1.4
  and 1.5 keep their generic meter labels.
- **FOCUS 1.2 writes Savings Plan charges as AWS's export does**
  ([#180](https://github.com/danjellesma/curgen/issues/180)). `ServiceName` is
  `Savings Plans for AWS Compute usage`, and the hourly fee and unused commitment are priced in
  `Hours` with their own amount in `ListCost` and `ContractedCost` instead of 0. `SUM(ListCost)` in
  the 1.2 file now includes those amounts, so it no longer equals CUR 2.0's public On-Demand total
  when there is a Savings Plan. Billed and effective costs, FOCUS 1.4 and 1.5, and CUR 2.0 are
  unchanged.
- **An EKS node has the same FOCUS SKU as the EC2 instance it is.** `SkuId` and `SkuPriceId` change
  for node groups, and their `SkuPriceDetails` use `InstanceType` instead of `x_InstanceType`.
  Costs and CUR 2.0 are unchanged.
- **Selectors match every service that has the field.** `engine`, `node_type` and `engine_version`
  never matched ElastiCache, `engine_version` never matched RDS, `instance_type` never matched
  OpenSearch, and `monthly_requests` never matched SQS or CloudFront, although the
  [selector reference](docs/reference/selectors.md) listed them. An event using one was logged as
  matching nothing. `tenancy` on capacity reservations, `domain_name` on CloudFront and `kms_key_id`
  on log groups now match too. The reference also lists the ECS services, ECS tasks and EKS node
  groups that `cluster_name`, `ecs_state`, `eks_state` and `task_definition` already matched.
- **An EKS cluster with node groups can no longer be deleted.** The cluster stopped billing while
  its nodes kept running and billing without it. As on AWS, `delete_eks_clusters` now refuses the
  cluster and reports it in `manifest.json`, so `--strict` runs fail. Delete the node groups first;
  the same hour is enough.
- **DynamoDB Standard-IA tables bill at Standard-IA rates**
  ([#172](https://github.com/danjellesma/curgen/issues/172)). A table with
  `table_class: STANDARD_IA` was priced and labelled as a Standard table. CUR 2.0 and FOCUS now
  write AWS's `IA-` usage types and product attributes, and ground truth uses the same rates, for
  provisioned and on-demand tables in all 36 regions. Costs change for scenarios that use the
  class; Standard tables bill as before. Ground truth records of DynamoDB tables add `table_class`,
  and the pricing snapshot's schema is 2.8.0.
- **`--days` works when a traffic flow or Marketplace subscription starts after the new end.** The
  run stopped with a validation error. They are now dropped like later events and anomalies, and
  the note counts each kind that was dropped.
- **Random EC2 stops, starts and terminations always pick an EC2 instance.** With other services in
  the scenario, a draw could pick a database or container task instead. Nothing happened, and the
  summary did not count the draw as skipped. Scenarios that mix `stochastic_events.ec2` stops, starts or
  terminations with other services now have the churn they ask for, so their bills change.
- **A bad value in a pattern or anomaly action is reported like any other scenario error.** `curgen`
  printed a Python traceback; it now names the pattern or anomaly, the action and the field.
- **Ground truth prices a Reserved Instance bought mid-run from its first hour.** One with a
  `discount_rate` and nothing to cover was recorded at no cost, while CUR 2.0 and FOCUS billed it.
- **Terminating an EC2 instance detaches its EBS volumes.** They stayed attached to an instance that
  no longer existed, so `delete_volumes` and `attach_volumes` refused them for the rest of the run.
  They now become available, keep billing until deleted, and ground truth records the change. A
  volume can no longer be attached to a terminated instance.
- **A price that is not a number falls back on its own.** In a custom pricing file, one bad value
  stopped the run for S3, RDS, API Gateway and CloudFront. For other services it replaced the
  resource's other prices too, turned on-demand DynamoDB usage into provisioned, or, for an AWS
  managed KMS key, went unreported. Now only that price uses its default, and `pricing_fallbacks`
  names it. The bundled prices are unaffected.

## [0.10.0] - 2026-12-27

This release writes CUR 2.0 values the way AWS spells them, makes a business day the default usage
pattern, bills API Gateway, CloudFront and S3 transfer at monthly volume tiers, and makes FOCUS
carry AWS Support fees and Spot list prices. It is breaking: check saved queries, filters and
expected costs when you upgrade.

**Breaking output change.** CUR 2.0 values now use AWS's own spellings. Queries and filters on
the old usage types, operations, units, product codes and `product` map keys break; there are
no aliases. The new spellings leave costs unchanged, except that S3 storage quantities and cost
shift by under 1% in scenarios with demand variation because growth noise is now seeded by the
bucket name.
`identity_line_item_id` is no longer a per-period row ordinal: key on
`(identity_line_item_id, identity_time_interval)`.

**Default usage and costs also change.** Demand-driven usage now follows a New York business day
unless the scenario sets `demand.cadence.profile: none` or `demand.enabled: false`. Scenarios that
already use `profile: business` without a `timezone` move from UTC to New York. See
[Changed](#changed) below.

**Some totals change too.** FOCUS billed and list totals rise in scenarios with a `support:` block,
and FOCUS list totals rise in scenarios with EC2 Spot. High-volume API Gateway and CloudFront usage
costs less. See [Fixed](#fixed) below.

Prices already in the snapshot and the CUR 2.0 and FOCUS schemas are unchanged.

| Where | Old | New |
|---|---|---|
| KMS product code | `AWSKMS` | `awskms` (CUR 2.0, FOCUS and scenario service maps) |
| RDS instance-hour usage type | `InstanceUsage:db.<family>.<n>xlarge` | `InstanceUsage:db.<family>.<n>xl`; families m1, m2, m3, m4, r3, r4, t2, t4g, x2g and `db.x1e.xlarge` keep the full `xlarge` |
| OpenSearch usage type | `ESInstance:<type>.search` | `ESInstance:<type>`; `product_instance_type` keeps `.search` |
| Network and Gateway Load Balancer usage type | `NLCUUsage`, `GLCUUsage` | `LCUUsage`; the operation tells the kinds apart |
| us-east-1 EKS and Fargate usage types | `AmazonEKS-Hours:*`, `Fargate-vCPU-Hours:perCPU`, `Fargate-GB-Hours` | `USE1-AmazonEKS-Hours:*`, `USE1-Fargate-vCPU-Hours:perCPU`, `USE1-Fargate-GB-Hours` |
| RDS instance-hour operation | `CreateDBInstance` | `CreateDBInstance:NNNN` by engine (`0002` mysql, `0014` postgres, `0018` mariadb, `0016` aurora-mysql, `0021` aurora-postgresql, `0010`/`0011`/`0012`/`0015` SQL Server Express/Web/Standard/Enterprise, `0020`/`0019` Oracle SE2 license-included/BYOL, `0005` Oracle EE BYOL, `0028`/`0029` Db2 SE/AE BYOL); storage and IOPS rows stay bare `CreateDBInstance`, and `RDS:ChargedBackupUsage` is `Not Applicable` |
| ElastiCache operation | `CreateCacheCluster` | `CreateCacheCluster:0001` (Memcached), `CreateCacheCluster:0002` (Redis), `CreateCacheCluster:Valkey` |
| DynamoDB operation | `CreateTable` | `CommittedThroughput` (provisioned capacity), `PayPerRequestThroughput` (on-demand requests), `StandardStorage` (storage) |
| OpenSearch operation | `CreateDomain` | `ESDomain` |
| Redshift operation | `CreateCluster` | `RunComputeNode:0001` |
| Load balancer operation | `CreateLoadBalancer` | `LoadBalancing:Application`, `LoadBalancing:Network`, `LoadBalancing:Gateway`, classic `LoadBalancing` |
| EKS cluster operation | `CreateCluster` | `CreateOperation` (extended support stays `ExtendedSupport`) |
| ECS Fargate operation | `RunTask` | `FargateTask` |
| API Gateway operation | `ApiGatewayRequest` | `ApiGatewayHttpApi` on HTTP APIs, `ApiGatewayWebSocket` on WebSocket rows (REST stays `ApiGatewayRequest`) |
| EBS operation | `CreateVolume` | `CreateVolume-Gp2`, `-Gp3`, `-Io1`, `-Io2`, `-St1`, `-Sc1` (standard stays `CreateVolume`) |
| Split cost row operation | the host's operation | `EKSPod-EC2` (EKS pods), `ECSTask-EC2` (ECS tasks) |
| KMS keys unit | `Hrs` | `Keys` (monthly rate, prorated quantity) |
| Secrets Manager units | `Hrs`, `Requests` | `Secrets`, `API Requests` |
| DynamoDB storage unit | `GB-Hrs` | `GB-Mo` |
| Lambda duration unit | `GB-Second` | `Lambda-GB-Second` |
| Fargate unit | `vCPU-Hours`, `GB-Hours` | `hours` |
| EKS unit | `Hrs` | `Hours` |
| `product` map | camelCase keys (`instanceType`, `regionCode`, `volumeType`, `storageClass`, `transferType`, ...) | sorted snake_case price-list attributes (`region`, `product_name`, `instance_type_family`, `operating_system`, `volume_type`, `storage_class`, `transfer_type`, `vcpu`, `memory`, ...); keys with a top-level column are gone (`instanceType` -> `product_instance_type`, `instanceFamily` -> `product_instance_family`, `instanceSKU` -> `product_instanceSKU`, `location` -> `product_location`, `locationType` -> `product_location_type`, `operation` -> `product_operation`, `usagetype` -> `product_usagetype`, `pricingUnit` -> `product_pricing_unit`, `productFamily` -> `product_product_family`, `sku` -> `product_sku`, `servicecode` -> `product_servicecode`); `billingMode` and `loadbalancerType` are removed |
| `product_location` | region code (`us-east-1`) | AWS price-list name (`US East (N. Virginia)`), blank on data transfer rows where `product_location_type` is blank too |
| `product_instance_family` | short family code (`r6g`, `db.r5`) | price-list wording (`General purpose`, `Memory optimized`, ...) |
| `resource_tags` keys | `user_CostCenter`, `user_app.kubernetes.io/name` | `user_cost_center`, `user_app_kubernetes_io_name`; the `tags` column keeps the original key |
| S3 `line_item_resource_id` | bucket ARN | bucket name |
| `identity_line_item_id` | `<YYYY-MM>-<9-digit ordinal>`, unique per row | 52-character lowercase base32 SHA-256 of the charge; the same charge keeps its ID across hours |
| `RIFee` | zero rate, blank operation, generic description, null normalization | hourly rate (cost / quantity), the covered product's operation, an AWS-style description and normalization |
| Savings Plan fee usage types | `ComputeSavingsPlans:1yr`, `EC2InstanceSavingsPlans:1yr` | `ComputeSP:<term><payment-option>` and `<region-prefix>-EC2SP:<family>.<term><payment-option>`, e.g. `ComputeSP:1yrPartialUpfront` and `USE2-EC2SP:t3.1yrPartialUpfront` |
| Savings Plan fee quantity, rate and description | `SavingsPlanRecurringFee` used the hourly dollar commitment as `line_item_usage_amount` with rate 0; `SavingsPlanUpfrontFee` had rate 0; descriptions said `Savings Plan <offering> recurring/upfront fee` | recurring fee has quantity `1` `Hrs` and rate = hourly recurring fee (quantity becomes the day's hours after rollup, rate stays hourly); upfront fee has quantity `1` `Quantity` and rate = cost; descriptions are `1 year Partial Upfront Compute Savings Plan` and `USD $43.80 one-time fee for ...` |
| Normalization columns | null on uncovered EC2 and RDS `Usage` rows | filled on EC2 `BoxUsage` and RDS instance-hour rows (RDS Multi-AZ doubles the factor); null on Spot and non-instance rows |

### Changed

- **CUR 2.0 values use AWS's real spellings.** Usage types, operations, units, product codes,
  product columns and the `product` map follow the AWS price list (see the migration table).
- **`identity_line_item_id` is stable per charge.** The same charge keeps one ID across hours,
  billing periods and restated-bill snapshots. A second identical charge in the same interval
  gets a different ID.
- **`RIFee` and uncovered usage rows carry what AWS writes.** `RIFee` rows have an hourly rate,
  the covered product's operation, an AWS-style description and normalization. Uncovered EC2
  `BoxUsage` and RDS instance-hour rows carry normalization; Spot rows stay null.
- **Savings Plan fee rows match AWS's spelling and rate arithmetic.** `SavingsPlanRecurringFee`
  rows use quantity `1` `Hrs` and the hourly recurring fee as both rate and cost (0 on an All
  Upfront plan); `SavingsPlanUpfrontFee` rows use quantity `1` `Quantity` and rate = cost. Usage
  types follow AWS's page (`ComputeSP:1yrPartialUpfront`, `USE2-EC2SP:t3.1yrPartialUpfront`) and
  descriptions read `1 year Partial Upfront Compute Savings Plan` or
  `USD $43.80 one-time fee for ...`. Quantity and rate are CURGen's reading, not shown on AWS's
  page. `savings_plan_*`, costs, covered usage and FOCUS are unchanged; `identity_line_item_id`
  changes on these rows because usage type, rate and description are in the hash.
- **The `product` map holds the AWS price list's snake_case attributes.** Every AWS usage row
  carries `region` and `product_name`, and no map key repeats a top-level `product_*` column.
- **Split cost rows use `EKSPod-EC2` and `ECSTask-EC2`.** They no longer copy the host's
  operation.
- **S3 resource IDs are bucket names in every output.** S3 storage growth noise is seeded by
  that ID, so storage quantities move by under 1% in scenarios with demand variation; rates and
  other costs are unchanged.
- **Business-cadence runs are faster, with byte-identical output.** With ground truth on,
  `--preset serverless --cadence business` drops from 9.8 s to 7.7 s and the default curve from
  7.0 s to 6.1 s, narrowing the business overhead from about 41% to about 25%. (#69)
- **Breaking: the default demand cadence is now `business`.** Scenarios that don't set
  `demand.cadence.profile` follow a smooth business day in `America/New_York`, 09:00 to 18:00 with
  two-hour ramps and daylight saving, instead of the three-block UTC curve. Usage quantities and
  costs move. Set `demand: {cadence: {profile: none}}` to get the previous output byte for byte.
  - `demand.cadence.timezone` now defaults to `America/New_York` instead of `UTC`. Scenarios that
    use `profile: business` or `--cadence business` without a time zone peak four or five hours
    later. Set `timezone: UTC` to keep the old hours.
  - `business_hours_utc` has no effect under this profile, on the `demand` block or an override.
    Setting it there now logs a warning, is listed in `diagnostics.ignored_fields` and fails
    `--strict`.
  - `demand.enabled: false` now means flat usage whatever the profile, and combining it with
    `profile: business` is no longer an error. (#72)

### Added

- **S3 data transfer out to the internet.** `data_transfer_gb` on `create_s3_buckets` and on S3
  baseline resources bills `DataTransfer-Out-Bytes`. No scenario could produce these charges before.
- **AWS managed KMS keys.** `key_manager: AWS` on `create_kms_keys` bills requests only, because AWS
  charges no monthly fee for them. They cannot be disabled or deleted.
- **`teaching/volume_tiers.yaml`** shows usage passing volume tiers across two accounts and a month
  boundary.
- **AWS's own dashboard queries now run in CI.** A test runs 14 of AWS's Cloud Intelligence
  Dashboards views on CURGen output, translated to DuckDB, and fails on blank columns or totals
  that do not match the CUR.
- **`gpu` in the `product` map** for EC2 instance types with a GPU count in AWS's price list.

### Fixed

- **FOCUS carries the AWS Support plan fee.** A support run gains one `Usage` row per billing
  period with `ListCost` gross and `BilledCost`/`ContractedCost`/`EffectiveCost` net of any
  discount, so `SUM(BilledCost)` and `SUM(ListCost)` match CUR 2.0. Runs without a `support:`
  block are unchanged. (#150)
- **FOCUS uses the On-Demand price as the list price of EC2 Spot rows.** `ListUnitPrice` and
  `ListCost` were at the Spot rate, so `SUM(ListCost)` fell short of CUR 2.0's
  `SUM(pricing_public_on_demand_cost)`. Contracted, billed and effective costs stay at the Spot
  rate. (#151)
- **High-volume API Gateway and CloudFront usage is billed at AWS's monthly volume tiers.** API
  Gateway charged its first-tier rate at any volume. CloudFront worked out tiers for each
  distribution alone and billed one blended rate that AWS never publishes. Usage is now counted
  across every account in the run, and each hour is billed at the tier the month has reached.
  Ground truth records each change with cause `usage_tier`. The `serverless` preset goes from
  $17,000 to $16,000 a month; other presets move by less than 1%. The later API Gateway and S3
  tiers, and CloudFront's tier above 5 PB, are new in the pricing snapshot (schema 2.7.0, 19 KB
  larger).

## [0.9.0] - 2026-12-24

This release corrects bills that did not match AWS, and adds inter-region data transfer, a daily
CUR 2.0 export, split cost allocation in FOCUS and Extended Support ground truth. Two things may
need action when you upgrade: timestamps in `manifest.json` and ground truth now end in `Z`, and
some scenario mistakes that used to be ignored now stop the run at load.

**Output format change (spec 3.32):** every timestamp in `manifest.json` and ground truth now ends
in `Z`, for example `2024-01-15T12:00:00Z`. Code that compares these strings, or compares the
parsed values with time-zone-naive datetimes, needs updating. DuckDB's `read_json_auto` now types
them as `TIMESTAMP WITH TIME ZONE`, so run `SET TimeZone='UTC'`. CUR 2.0, FOCUS and all values are
unchanged, and `curgen score` still reads older runs. The rule for inputs and outputs is in
[Timestamp Formats](docs/OUTPUT_FORMAT_SPEC.md#timestamp-formats). (#58)

A scenario time with an offset is now converted to UTC at load, so its UTC days drive schedules and
file names. A credit or refund date written as a time with an offset uses the UTC day and is
rejected unless that is midnight; before, the offset was dropped.

Bug fixes that correct wrong bills. **Output changes** for scenarios that hit one of these cases,
including some shipped presets; existing prices and output schemas are unchanged.

### Added

- **Inter-region data transfer.** A scenario can declare `traffic.inter_region` flows between two
  regions. The sending region bills `<SRC>-<DST>-AWS-Out-Bytes` at AWS's rate for that pair (for
  example $0.01/GB between us-east-1 and us-east-2, $0.02/GB from us-east-1 to most others) and the
  receiving region gets the matching `<DST>-<SRC>-AWS-In-Bytes` row at $0. CUR 2.0 and FOCUS name both
  regions, and ground truth records the GB and cost of each side. The new
  `teaching/inter_region_traffic.yaml` shows three pair rates. Rates for all 36 regions come from the
  AWSDataTransfer offer of 2026-12-10 and add 7 KB to the pricing snapshot (schema 2.6.0). Output of
  existing scenarios is unchanged. (#64)
- **Ground truth records Extended Support.** Each resource billed for RDS or EKS Extended Support
  gets one `extended_support` record per billing period, with the engine version, support year,
  vCPUs, hours and list-price cost of the surcharge lines. The new
  `scenarios/teaching/extended_support.yaml` shows them beside standard-support peers. Runs with no
  Extended Support charge are unchanged. (#63)
- **Amazon Bedrock FOCUS rows follow FOCUS 1.5 AI model billing.** Token rows bill per
  `1000000 Tokens` with exact per-million unit prices while still reporting raw `Tokens` in
  `ConsumedQuantity`; `SkuPriceDetails` gains `TokenDirection`, `TokenCacheAction`,
  `ModelDeveloper`, `ModelFamily`, `ModelId` and `ModelVersion`, and `ServiceSubcategory` becomes
  `Generative AI`. FOCUS 1.4 output keeps only the `x_` keys. Bedrock cache rows' `SkuId`s and
  every Bedrock `SkuPriceId` change; costs, CUR 2.0, ground truth, prices and schemas are
  unchanged. The `ai-app` preset adds a cached support-agent endpoint.
- **`--cur-granularity daily`** (or `output.cur.granularity: daily`) writes the whole CUR 2.0 export
  with one row per UTC day, as an AWS daily export does. It covers commitment and split cost
  allocation rows, and its totals match the hourly run. The default stays hourly, and
  `--fidelity aggregated` still mixes daily and hourly rows unless you add it. (#28)
- **A fixed resource name can be used again after its resource is deleted**, as on AWS, including by
  a recurring pattern. Both resources report the same ID, and each keeps its own tags, settings,
  cost and ground truth history. (#138)
- **FOCUS carries split cost allocation.** With `--split-cost-allocation` (or
  `output.split_cost_allocation: true`), each EKS node group and ECS-on-EC2 host charge is replaced by
  one row per pod or task plus one for unused capacity, with the `Allocated*` columns filled. The
  shares are the ones CUR 2.0 reports, and FOCUS totals do not change. Output is unchanged with the
  option off. The `kubernetes` preset has it on, so its FOCUS output has more rows. (#55)

### Fixed

- **Inter-AZ transfer rows keep their `product_from_*` and `product_to_*` columns when a scenario has
  commitments.** They were null in any run with a Reserved Instance or Savings Plan. Costs were right.
- **Bedrock cache tokens with no cache price are reported as a pricing fallback.** They are still
  not billed, but the run summary now shows them and `--strict` catches them.
- **FOCUS no longer labels Bedrock input tokens as output tokens** in scenarios with commitments,
  for models that charge the same rate for both (such as Llama 3.3 70B). Costs were right.
- **Baseline resources apply the usage settings they accept**: `lcu_hours` on ELB, `iops` on RDS,
  `storage_gb` and `storage_class` on S3 buckets, `bucket_name` on S3 (only when `count: 1`), and
  `storage_gb` on DynamoDB as a synonym for `storage_gb_ddb`. `state: stopped` now starts a
  baseline RDS instance stopped, and it can be started again with `start_rds_instances`. (#105)
- **The shipped baseline S3 buckets declare a size** (`saas_startup`, `mid_size_saas`,
  `organization` and `steady_estate`), so they bill storage instead of $0; their totals increase.
- **`count` above 1 with an explicit name no longer crashes the run.** Log groups, S3 buckets, EKS
  clusters, SQS queues, SNS topics, OpenSearch domains and Bedrock endpoints now add a suffix to
  the name for each resource, as ECS already did. FIFO names still end in `.fifo`. A name with
  `count: 1` is used as written. (#107)
- **`mid_size_saas` declares the right cost for `forgotten_qa_databases`**: $1.50945 an hour, which
  is what the scenario bills, instead of $1.05. The bill is unchanged. (#106)
- **`production_realistic_full` and `full_lifecycle_test` attach their node groups, services and
  tasks to clusters that exist.** They named clusters the scenario never created. Resource names
  change and totals move by about 0.1% or less.
- **Ground truth records what actually caused a change.** `cause` was `scripted_event` on every
  lifecycle record. Changes from stochastic events now say `stochastic_event`, and an RDS instance
  that restarts by itself says `automatic_restart`. A change that completes later keeps the cause
  that started it. Costs, deltas and anomaly results are unchanged. (#119)
- **Bare metal reserved instances use AWS's normalization factors.** Types such as `m5.metal` had
  half the real value, so a size-flexible metal RI covered half the usage it should in other sizes,
  and other sizes covered twice as much metal. (#100)
- **Scaling up an ECS service now bills the extra tasks**, and ground truth records the increase.
  They used to stay pending for the rest of the run. (#94)
- **EKS node groups bill exactly `desired_size` nodes.** Groups with more instance types than nodes
  were billed for too many, and an empty group was billed for one. Split cost allocation uses the
  same count, and demand variation no longer restarts a node group or ECS service scaled to zero.
  (#95)
- **Create events apply the usage settings they accept**: `storage_gb` on S3 buckets,
  `monthly_requests` on SQS queues, KMS keys and CloudFront distributions, `monthly_notifications`
  on SNS topics, `data_transfer_gb` on NAT gateways, `lcu_hours` on load balancers and `iops` on RDS
  instances. The `serverless` preset now bills its CloudFront requests, so its catalogued spend goes
  from $14,000 to $17,000 a month. (#96)
- **Also applied now:** `invocation_count` on `create_functions`, `ami_type` on
  `create_eks_nodegroups`, `allocation_id` on `create_nat_gateways`, `ebs_volume_type` on
  `update_opensearch_domains` and `rotation_enabled` on `update_secrets`. (#96)
- **A stopped RDS instance keeps billing its storage and provisioned IOPS** until it is deleted, as
  on AWS. Only instance hours and Extended Support stop; the whole instance used to bill $0. Ground
  truth records the smaller cost drop, and storage still bills while an instance stops or starts.
  (#110)
- **A stopped RDS instance restarts by itself after seven days in a row**, as on AWS, and bills
  instance hours again. A baseline instance with `state: stopped` counts from the start of the
  simulation. (#112)
- **S3 storage updates write a ground truth `state_change` with their `cost_delta`.** (#97)
- **Stochastic deletes of Lambda functions, EBS volumes, DynamoDB tables and RDS instances honour
  their `selector`.** They could delete resources the scenario meant to protect. Presets that use
  such a selector change slightly; `solo` goes from $430 to $460 a month. (#98)
- **Cancelling a KMS key deletion cancels its timer.** A key whose deletion was cancelled and
  scheduled again was deleted when the first window ended; now only the latest schedule counts. (#104)
- **The `cluster_name` selector matches ECS services and tasks by exact name**, so `prod` no longer
  selects `prod-east`. (#99)
- **An explicit `0` is used instead of the default** where zero is valid, such as `desired_size` and
  `monthly_requests`. Log `retention_days: 0` and out-of-range stochastic size and capacity ranges
  are now load errors. (#101)
- **Deleting a Lambda function twice is refused** the second time when calling the director directly.
  Scenario runs are unchanged. (#117)
- **`--days` and `--start` apply to bundled scenarios**, not only to local files. (#102)
- **The gp3 throughput line item description names the right unit.** It said `per GiBps-month` for a
  rate that is per MiBps-month, and now uses AWS's wording, `$0.04 per provisioned MiBps-month of
  gp3`. Costs are unchanged. (#108)
- **`--fidelity aggregated` keeps empty commitment columns null.** Daily Savings Plan and
  reservation rows wrote `0.0` in cost columns that are null on the hourly rows, so `IS NULL`
  gave different answers within one file. Totals are unchanged. (#129)
- **Ground truth state changes form an unbroken chain.** `previous_state` skipped the intermediate
  state on RDS stops, Redshift pauses, ECS deletes, and EKS, ElastiCache and OpenSearch updates. It
  now always matches the resource's preceding record. Costs are unchanged. (#125)
- **gp3 throughput is billed in AWS's `GiBps-mo` unit** instead of `MBps-Mo`. Usage is 1,024 times
  smaller and the rate 1,024 times larger, so costs are unchanged. FOCUS reports `GiBps-Months`.
  (#122)
- **EBS storage and IOPS descriptions use AWS's wording**, including the region spelling AWS uses
  for each volume type. Rates and costs are unchanged. (#123)
- **Creating a fixed resource name that is still in use is now a load error** instead of a crash
  partway through the run. This covers recurring patterns, scripted events, anomalies and baseline
  S3 buckets, and the message names both creates. If it depends on what a delete's selector picks,
  the run stops with an error that names the event. (#126, #138)

### Changed

- **Pattern schedules do exactly what they say, or fail to load.** Day-name ranges such as
  `mondays 09:00-17:00` now run their end actions, and an overnight range such as
  `weekdays 22:00-06:00` closes on the next day. Trailing text (`daily 09:00-17:00 except fridays`),
  out-of-range times and ranges with equal start and end are load errors. (#103)
- **Unknown baseline and waste fields are now load errors.** `BaselineResource` and `WastePattern`
  use `extra="forbid"`, so a misspelled key fails with a message naming the field and its
  location instead of being accepted silently. Fields a baseline service or waste type accepts
  but never reads (and the reserved `growth_curve` / `tech_mix` sections) are listed under
  `diagnostics.ignored_fields`.
- **`--strict` now fails on ignored fields and skipped events too.** `manifest.json` carries
  `diagnostics.ignored_fields` and `diagnostics.event_warnings` (for `create_eks_nodegroups`,
  `create_ecs_services` and `run_ecs_tasks` with no existing cluster, `modify_instance_type`
  without `new_instance_type`, updates that set nothing, and skipped commitment actions), and `curgen run --strict` exits
  `3` when either is non-empty. Without `--strict` those runs still exit `0` and bills are
  unchanged.
- **Runs with demand variation are faster, most of all with `--cadence business`.** The `serverless`
  preset takes 9.6 s instead of 12.5 s with the business cadence, and 7.0 s instead of 8.1 s without
  it. Output is byte-identical. (#69)

## [0.8.0] - 2026-12-22

This release makes a run easier to test against. `curgen score` grades an anomaly detector on what
really happened, `contract_truth.json` records the contract terms and what each month was invoiced,
and scenarios can run EC2 Spot instances. Nothing here is breaking: existing scenarios produce the
same CUR and FOCUS output, and no price changed. The details are in the sections below.

### EC2 Spot instances

- **EC2 launches and baselines take `purchase_option: spot`.** A new [`spot`](docs/scenarios.md#spot)
  block declares the discount off on-demand, with optional per-type overrides and a daily price
  variation. There is no default discount, because CURGen has no published Spot price to use: Spot
  without the block is a load error.
- **Spot bills as `SpotUsage:<type>` in CUR 2.0** at the Spot rate, with the on-demand rate kept in
  `pricing_public_on_demand_rate` and `_cost`. FOCUS marks it `Dynamic`. No Reserved Instance or
  Savings Plan ever covers it.
- **`interrupt_spot_instances` ends running Spot instances.** Ground truth marks those records
  `interrupted: true`, every Spot record `purchase_option: "spot"`, and daily price changes
  `cause: "spot_price"`.
- **New selector key `purchase_option`, and a teaching scenario,**
  `scenarios/teaching/spot_instances.yaml`. Runs without Spot are unchanged.

### Detector scoring and observed anomaly truth

- **`curgen score` grades a detector's findings against a run's answer key.** Pass a run directory
  and a findings file in either JSON array or CSV-with-header form (chosen by extension, each row
  carrying a required `timestamp` and optional `service`, `account_id` and `resource_id`). Fired
  and unattributed anomalies are eligible, `not_fired` anomalies are listed but never counted as
  missed, and findings match a `[start, start + window_hours)` window (default 24 hours; a bare
  date matches its whole UTC day) when every supplied field agrees with `observed`. A finding
  matching several anomalies credits the most recently started one; extra findings for a detected
  anomaly are duplicates, unmatched findings are false positives, and the report totals detected,
  missed, not_fired, false positives, duplicates, recall, precision, F1 and mean hours to detect
  (ratios are null when their denominator is zero). `--min-recall` and `--min-precision` exit `4`
  when a threshold is missed or its ratio is null; missing or malformed run/findings input exits
  `1`. The report gives no savings advice. See
  [Test anomaly detection](docs/guides/anomaly-detection.md#scoring-a-detector).
- **`ground_truth/anomalies.json` gains an `observed` object per anomaly recording what actually
  happened:** `status` (`fired`, `not_fired` or `unattributed`), event counts, `first_change_at`,
  the measured list-price `cost_delta_per_hour`, `ended_at`, and sorted `resource_ids`,
  `product_codes`, `services` and `account_ids`. `unattributed` covers commitment purchases and
  expiry (or an anomaly with no events), where there is no resource-level state change to
  attribute. Timestamps are ISO 8601 UTC with `Z` or null. The JSONL stream, CUR, FOCUS and
  `manifest.json` are unchanged. See
  [Anomalies](docs/OUTPUT_FORMAT_SPEC.md#anomalies-anomaliesjson).

### Contract ground truth

- **`ground_truth/contract_truth.json` records a run's contract facts and period totals.** Written
  when ground truth is enabled and the run has a discount, credits, refunds, tax, support,
  Marketplace subscriptions or any commitment. It echoes the resolved objects (with each
  commitment's scope and provider-priced upfront and recurring fees), and gives one entry per CUR
  billing period with `billed_by_line_item_type`, the invoice total `billed_invoice` from the final
  CUR 2.0 files, and period-level Savings Plan and Reserved Instance commitment, used, utilization
  and coverage figures computed as ratios of period sums. Inapplicable values are `null` or `[]`.
  The JSONL stream, CUR, FOCUS and `manifest.json` are unchanged. See
  [Contract truth](docs/OUTPUT_FORMAT_SPEC.md#contract-truth-contract_truthjson).

## [0.7.0] - 2026-12-22

This release makes bills messier in the ways real ones are: tags can be missing, misspelled or
activated late, with an answer key for the true allocation, and an open month can be delivered as a
series of restated bills. Both are opt-in. Bundled prices are now audited on every import, and no
price changed. The details are in the sections below.

### Breaking

- **`CommitmentPricingProvider` takes `rates_dir` instead of `parquet_path`**, and `curgen.data` has
  `COMMITMENTS_RATES_DIR` instead of `COMMITMENTS_PRICING_PARQUET` (see
  [Smaller commitment price refreshes](#smaller-commitment-price-refreshes)). The CLI is unaffected.
- **A scenario that already declared `tagging_policy` now gets different tags.** The block used to be
  parsed and ignored. Among the shipped scenarios this affects only
  `scenarios/production_realistic_full.yaml`, whose resources now also show its default tags.
  Scenarios without the block are unchanged.

### Readable Marketplace names in the run summary

- **The run summary's top services name AWS Marketplace products** (`Acme Observability Pro`)
  instead of showing their opaque product code. The CUR itself is unchanged.

### Smaller commitment price refreshes

- **Reserved Instance and Savings Plan rates are now CSV files in `pricing/commitments/`** instead of
  `pricing/aws_commitments.parquet`. Git stores only the lines a refresh changes, not the whole
  file again, and a pull request shows them. No rate changed.
- `CommitmentPricingProvider` takes `rates_dir` instead of `parquet_path`, and `curgen.data` has
  `COMMITMENTS_RATES_DIR` instead of `COMMITMENTS_PRICING_PARQUET`.

### Auditable pricing imports

- **`pricing/pricing.lock.json` records where each bundled price file came from:** its hash, the
  exporter commit, the data snapshot, the AWS offer dates and every accepted price change. CI
  fails if a pricing file no longer matches it, so prices can't be edited by hand.
- **The import gates check every price.** A price that disappears, or moves by more than 10%, now
  stops an import until it is accepted with `--allow-removed` or `--allow-price-change`. Before,
  only a missing service or region did. An import also needs a manifest that names a committed
  exporter version and a data snapshot. No bundled price changed.

### Realistic tag projection and tag ground truth

- **`tagging_policy` now works instead of being parsed and ignored.** A top-level
  [`tagging_policy`](docs/scenarios.md#tagging_policy) block makes the tags shown in CUR 2.0
  `resource_tags` / `tags`, FOCUS `Tags` and split-cost host tags a deterministic, messy projection
  of each resource's canonical tags: untagged resources, dropped required keys, key spellings,
  value cases, projection-only default tags, and required keys activated after a number of days.
  Canonical tags are never mutated, so selectors and `modify_tags` still see them. Projections are
  seeded from the scenario seed and resource ID, independent of `world.random` and iteration order.
  Without the block, output is unchanged and golden fixtures are unaffected.
- **Tag ground truth.** When ground truth is enabled and `tagging_policy` is declared, the run also
  writes `ground_truth/tag_truth.json` (schema in
  [Tag truth](docs/OUTPUT_FORMAT_SPEC.md#tag-truth-tag_truthjson)): the echoed policy and one
  per-resource entry sorted by `resource_id` with `canonical_tags`, `true_allocation` (each
  required key's canonical value or `null`), the `projected` details and `activation` timestamps.
  The JSONL stream is unchanged, and `--no-ground-truth` writes no tag truth file. Invalid policies
  (out-of-range shares, protected keys, colliding variants, an activation key that is not required,
  a non-zero variant share with no variants, extra keys) are load errors.

### Restated bill CUR 2.0 deliveries

- **CUR 2.0 can replay an open billing period as a restated bill.** Opt in with
  [`output.cur.restated_bill.enabled`](docs/scenarios.md#output) (default `false`) or
  `curgen run --restated-bill` (`--no-restated-bill` forces it off; the CLI flags override
  `enabled` only). The scenario-only knobs are `snapshot_interval_hours` (default 24, 1–744),
  `late_arrival_lag_hours` (default 6, 0–8760), `service_lag_hours` (default `{}`, mapping
  `line_item_product_code` to a lag in hours, 0–8760, that overrides the base lag) and
  `post_close_days` (default 3, 0–14). Each billing period is written as dated executions in AWS
  Data Exports' create-new delivery layout:
  `cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-00001.<codec>.parquet`
  with a matching manifest adding `executionId`, `snapshotTime`, `final` and `invoiced`; the
  `execution_id` is a deterministic short hash of the seed, billing period and snapshot index.
  Snapshot times come from the simulated calendar — the schedule starts at
  `max(period_start, sim_start)` and snapshots are taken every `snapshot_interval_hours` strictly
  after that start (nothing before simulation start, and the start instant itself is not emitted),
  plus a close snapshot at the period end and a final snapshot `post_close_days` after close — with
  colliding times deduplicated. Usage rows appear once
  `line_item_usage_end_date + lag(product_code) <= snapshot time` (daily-aggregated rows use their
  daily end), period-tail rows (credits, refunds, tax and the support plan fee with its discount
  row) appear only from the close snapshot onward, and non-final snapshots carry a null
  `bill_invoice_id`. The top-level per-period manifest becomes a latest pointer to the final
  execution; `cur2_parquet_files` decides per billing period, using a restated period's latest
  pointer only (raising `incomplete restated-bill output; latest manifest missing` if it is absent
  and never globbing the snapshot execution folders) while default-layout periods read as before,
  so `curgen query` and the `cur2` view see only the latest (final) version; there is no bare data
  file at the old path when enabled.
- **`manifest.json` records the effective restated-bill config** under
  `output.cur.restated_bill` (`enabled`, `snapshot_interval_hours`, `late_arrival_lag_hours`,
  `service_lag_hours` with sorted keys, `post_close_days`) only when the option is enabled; the key
  is absent when disabled, so the default manifest is byte-identical.
- **Default output is unchanged.** With the option off, every new branch is gated and output is
  byte-identical. The final snapshot equals the default output row-for-row (same
  `identity_line_item_id` values), `--jobs 1` and `--jobs N` produce byte-identical output, and it
  works with `--fidelity aggregated`. FOCUS output keeps writing once and ground truth is
  unchanged.

## [0.6.0] - 2026-12-18

This release covers the contract side of a real bill: EDP and private-pricing discounts,
credits, refunds and tax, AWS Support plan fees, Marketplace subscriptions, RDS and EKS extended
support, inter-AZ data transfer and split cost allocation. It also adds a demand model with a
business-hours cadence, seasonality and trend, FOCUS 1.5, scenario templates, and multi-threaded
rendering and writing. The details are in the sections below.

### Breaking

Default output changes in several ways. Re-check anything that pins row counts, IDs, file paths
or quantities against a 0.5.0 run.

- **`identity_line_item_id` restarts each month** as `<YYYY-MM>-<9-digit ordinal>` and is no
  longer a run-wide integer (see [Concurrent billing periods](#concurrent-billing-periods)).
- **Non-EC2 usage follows a demand curve by default.** Quantities vary by weekday, business hours
  and daily noise, and storage grows month by month. `demand: {enabled: false}` gives you the old
  flat quantities again (see [Realistic demand curve for non-EC2 usage](#realistic-demand-curve-for-non-ec2-usage)).
- **FOCUS defaults to 1.5**, so the data file is `curgen-focus-v1_5.parquet`. Pass
  `--focus-version 1.4` to keep the old file.
- **FOCUS `ServiceName` follows the AWS product code.** EBS, NAT Gateway and EKS node group rows
  now report Amazon Elastic Compute Cloud, and their `SkuId` and `SkuPriceId` change with it.
- **EBS rows bill under `AmazonEC2`** in CUR 2.0, as in AWS.
- **Zero-quantity component rows are gone.** They were about 30% of the rows in a typical preset.
  Costs are unchanged.
- **Other value changes:** zonal resources spread across the region's Availability Zones, and
  CloudFront usage types and operations use the edge-geography spelling. Presets get realistic
  account IDs, management accounts and a single usage rhythm, and default resource names change.
- **Memory:** a year-long `medium` run peaks at about 8.9 GB RSS instead of 6.7 GB, because four
  months are written at once. Lower `--jobs` to trade speed for memory.

### Concurrent billing periods

- **CUR 2.0 writes several months at once.** Each calendar month's file is rendered and written
  by its own worker, so the single-threaded Parquet encoder no longer serializes a long run. The
  `--jobs` budget is split between months and the chunk pool inside each month, keeping the total
  at `--jobs` threads: a one-month run renders its chunks on every worker, a year-long run writes
  four months at once. Credits, refunds, tax and the support fee are still computed strictly in
  month order (each month accumulates its own charges, then waits for the previous month's tail),
  so their amounts are unchanged. Output is byte-identical for every `--jobs` value.
- **Breaking output change: `identity_line_item_id` restarts each month.** It was a run-wide
  `1..n` integer; it is now `<YYYY-MM>-<9-digit ordinal>`, for example `2026-11-000000001`,
  numbered in file row order across every row type in the month (usage, discount, commitment,
  split cost, Marketplace, adjustment and support rows). The month prefix keeps IDs unique across
  the run, and per-month numbering matches AWS, which only promises uniqueness within a billing
  period. Consumers that parse the old integer IDs need updating. Every other column is unchanged:
  the golden fixture differs only in this column.
- **Effect.** On the `medium` preset over 365 days (8 cores, default 4 workers, no ground truth),
  the write phase dropped from 2m36s to 1m42s, and peak RSS rose from 6.7 GB to 8.9 GB because
  four months each hold a Parquet row group of buffered rows.

### Faster business cadence

- **`cadence.profile: business` costs much less, and no output changes.** The demand process
  computes each service's curve once per hour instead of once per resource, skips resources on
  flat stretches (daytime peak, night, weekend) where the multiplier cannot move, and draws each
  resource's daily noise once. Ground truth and the interval ledger no longer price a
  demand-driven change twice. With ground truth on, `--preset serverless --cadence business`
  drops from 19.2 s to 12.2 s and `large_multi_service` from 8.7 s to 6.9 s; the default curve is
  a little faster too. Output is byte-identical for both curves (#69).

### Demand re-basing

- **A scripted update always becomes the new demand baseline.** The demand process recognised a
  scripted `update_*` by comparing the attribute with the value it last wrote, so an update that
  wrote exactly that value was ignored: later hours kept scaling the old baseline, and ground
  truth's `demand.attributes[*].baseline` and `demand_variation_cost` were wrong from then on.
  Update handlers now name the attributes they set, and demand and ground truth both adopt them.
  An update of one attribute leaves the resource's other baselines alone. Output changes only for
  scenarios that hit the coincidence (#71).

### Seasonality and trend

- **Long-term demand variation.** `demand.seasonality` selects a yearly `profile` (`none`,
  `retail` or `b2b`), scales its deviation from `1.0` with `amplitude`, and accepts an optional
  twelve-value `monthly` list (January through December) that replaces the profile. Each month's
  effective value `1 + amplitude * (raw - 1)` is treated as its mid-month level and interpolated
  linearly by UTC date between adjacent midpoints, wrapping December to January, so there is no
  step at a month boundary. `demand.trend_pct_per_month` adds compound growth (negative for
  decline) as `(1 + pct / 100) ** (elapsed_days / 30)` anchored to the simulation start UTC
  date, and `demand.month_end_factor` multiplies the last three UTC calendar days of each month.
- **How it composes.** The total elastic multiplier is the short-term weekly/business-hours/noise
  factor times seasonality, trend and month-end. Damping applies to the short-term factor only, so
  autoscaled capacities follow a slow change in full, and the combined factor keeps the existing
  floor. Storage attributes are unaffected and still grow only through
  `storage_growth_pct_per_month`. Because the long-term factor is constant within a UTC day and
  demand blocks already change daily, it adds no new interval splits. Per-resource-type overrides
  accept all three knobs; a seasonality override replaces the whole block.
- **Unchanged when omitted, and recorded when used.** With the new fields at their defaults
  (`0.0`, `1.0`, `profile: none`) output is byte-identical to before, and `manifest.json` is
  unchanged. When any is non-default the manifest's `demand` block gains
  `trend_pct_per_month`, `month_end_factor` and a `seasonality` object carrying the profile,
  amplitude and effective twelve monthly values. Configuration rejects a `monthly` list that is
  not exactly twelve positive values, an unknown profile and out-of-range knobs.

### Faster year-long runs

- **CUR 2.0 and FOCUS rows render on several threads.** Turning a chunk of hourly rows into an
  Arrow table now runs on worker threads while the main thread keeps expanding the ledger and
  writing Parquet. Results come back in order with their row offsets fixed up front, so the
  files are byte-identical for every worker count. `curgen run --jobs N` (or `-j N`, or the
  `CURGEN_JOBS` environment variable) sets the count; the default is the available CPUs, at
  most 4, since each Parquet file is still encoded by one thread and more workers only add
  memory (about one 65,536-row chunk each).
- **Per-run work no longer repeats per billing period.** The CUR 2.0 tag arrays covered every
  interval of the run but were rebuilt for each month, which made the write phase grow with
  months times intervals. They are built once. Interval tabulation reads attributes directly
  instead of deep-copying every record with `dataclasses.asdict`, and ground-truth records use
  the C JSON encoder.
- **Effect.** The `medium` preset over 365 days went from 9m07s to 5m11s on an 8-core machine
  (write phase 5m55s to 2m26s) with identical output and unchanged peak memory. The 10K-resource
  scale test's memory ceiling rises from 2 GiB to 2.5 GiB to cover four render workers.

### Business-hours cadence

- **A smooth, time-zone-aware business cadence**
  ([#57](https://github.com/danjellesma/curgen/issues/57)). A new nested `demand.cadence` block
  takes `profile` (`none`, the default, or `business`), `timezone` (an IANA name such as
  `America/New_York`), `hours` (`"HH:MM-HH:MM"` local, start before end) and `ramp_hours`
  (smooth cosine ramps before open and after close; `0` is a step; ramps may not cross local
  midnight). Under `business`, each UTC hour is evaluated at its midpoint converted to local
  time, so daylight saving follows the local clock. Weekends and noise are keyed by the local
  date, `business_hours_utc` is ignored, storage still grows once a day without shrinking
  overnight, and damped capacities still follow at half swing. `profile: none` leaves the
  original three-block UTC curve and all existing output byte-identical.
- **Hourly evaluation, but splits only on a real change.** The director re-evaluates the curve
  each hour under the business profile yet records a billing change only when a metered value
  actually moves, so plateau and night hours add no interval splits. Ground truth keeps demand
  changes as `state_change` records with `cause: "demand"` and never puts them in
  `expected_cost_changes` or anomaly metadata, so CUR 2.0, FOCUS and ground truth still
  reconcile.
- **Per-type opt-out and a CLI switch.** A per-resource-type override may set
  `cadence: none` to keep that service family on the three-block curve (for overnight batch
  workloads). `curgen run --cadence none|business` overrides `demand.cadence.profile`, and
  `--cadence business` also enables demand; in YAML, a business cadence with
  `demand.enabled: false` is a validation error. `manifest.json` now carries a top-level
  `demand` block recording `enabled` and the effective `cadence` profile, timezone, hours and
  ramp. The scenario docs explain how the cadence composes with hand-written schedules.
- **Per-type demand blocks.** Demand blocks are now resolved per resource type, so a per-type
  `business_hours_utc` override re-prices at that type's own boundaries instead of the
  account's.
- **Cost.** `--cadence business` adds interval splits during the ramps: on
  `large_multi_service` wall time rises about 30% and output size about 1.5x; on the
  `serverless` preset wall time rises about 76%. Runs without it are unchanged.

### Demand variation in ground truth and a usage inventory

- **Ground truth separates normal variation from real changes**
  ([#56](https://github.com/danjellesma/curgen/issues/56)). A `state_change` record with
  `cause: "demand"` now carries a `demand` object: the applied factor, each owned attribute's
  baseline and value, and the resource's hourly list cost at baseline and now. Each
  `hourly_checkpoint` gains `demand_variation_cost`, the hour's cost above or below baseline
  demand, so a detector can score against `total - demand_variation_cost` and not against the
  weekly rhythm. It is `0.0` when demand is off or nothing is varied.
- **Observer hook signature.** `Observer.on_demand_change` takes a third argument,
  `detail: DemandChangeDetail | None`. An observer that still overrides the original
  two-argument form keeps working: the director checks the signature once per class and calls
  it without `detail`.
- **Generated usage inventory.** `docs/reference/demand.md` lists every resource type's metered
  attributes the demand process varies (full curve, damped or storage growth) and every type it
  leaves flat with the reason, generated from `DEMAND_ATTRIBUTES` and the new
  `DEMAND_FIXED_SERVICES`. A test fails if a modelled resource type is in neither list.

### RDS and EKS extended support

- **New scenario flags and director actions.** `extended_support` (RDS and EKS) and RDS
  `extended_support_tier` (`yr1_yr2` or `yr3`) can be set on create events, and
  `update_rds_extended_support` / `update_eks_cluster_extended_support` flip them later in a run.
  The flag is only valid for the mysql and postgres engines on RDS; the model rejects it
  elsewhere.
- **Real AWS usage types.** The RDS surcharge is `ExtendedSupport:Yr1-Yr2:MySQL5.7` /
  `ExtendedSupport:Yr3:PostgreSQL11`, billed per vCPU-hour and doubled for Multi-AZ. EKS adds
  `AmazonEKS-Hours:extendedSupport` on top of the standard cluster hour. Both carry the usual
  region prefix outside us-east-1.
- **Rates come from the 2026-12-11 AmazonRDS and AmazonEKS offers** in pricing artifact 2.5.0.
  The EKS extended-support surcharge and the RDS vCPU count for every instance class are
  region-invariant, so 2.5.0 stores them once in a new top-level `global` block instead of
  repeating them in each region; the per-region RDS extended-support rates stay under each
  region. The vCPU map covers 413 DB instance classes and scales the per-vCPU surcharge with
  the instance.
- **Default output is unchanged.** Extended support is off unless a scenario sets it, so existing
  scenarios and the golden fixtures bill exactly as before.

### Scenario-declared inter-AZ data transfer

- **A scenario can now declare inter-Availability-Zone data transfer**
  ([#39](https://github.com/danjellesma/curgen/issues/39)) with a top-level `traffic.inter_az` list.
  Each flow selects a source and a destination group of zonal resources by selector, a one-way
  `gb_per_hour`, an optional hourly window (`start_hour`, `end_hour`), an optional `account_id`
  filter and an optional `pattern` (`constant`, `linear`, `step`, `seasonal` or `seeded_random`,
  with its amplitude, period, step, noise, seed and min/max clamps). Selectors bind once when the
  flow starts and only EC2, EBS, RDS, ElastiCache, OpenSearch and Redshift can join a group; each
  distinct source zone and destination zone contributes one representative resource, and the hourly
  volume is split equally across the zone pairs whose zones differ. The pattern runs against hours
  since `start_hour` and is clamped at zero.
- **Every differing pair is billed in both directions**, at AWS's regional data-transfer rate, as
  `AmazonEC2` `DataTransfer-Regional-Bytes` usage: the sender row's `line_item_availability_zone` is
  the source zone and the receiver row's is the destination zone. Those rows are the only rows that
  populate `product_from_location`, `product_from_location_type`, `product_from_region_code`,
  `product_to_location`, `product_to_location_type` and `product_to_region_code`, which are now in
  scope in the pinned CUR 2.0 schema and stay null everywhere else. A flow whose group selects
  nothing, or whose groups sit in one zone, is skipped with a warning and a `zero_match_events`
  diagnostic whose action is `inter_az_traffic`. Scenarios without the block are unchanged, and
  traffic no flow declares is still not inferred.

### Presets follow the demand curve alone

- **Usage no longer gets its business-hours rhythm twice.** The `serverless`, `ai-app` and
  `kubernetes` presets moved Lambda, API Gateway, Bedrock and EKS node group usage with a
  hand-written weekday schedule while the demand curve applied its own, which made the
  day-to-night swing far deeper than intended. The schedules are gone and each resource declares
  one steady level, chosen to keep 30-day spend within about 10% of before. Output of these
  three presets changes; the `kubernetes` catalog figure is re-measured (#70).

### Realistic demand curve for non-EC2 usage

- **Non-EC2 metered usage now varies by default.** A new top-level `demand:` block, on unless the
  scenario opts out, gives every service but EC2 a demand curve: weekdays above weekends,
  business hours above off hours, and one noise draw per resource per UTC day, so resources do
  not move in lockstep. The services that move are Lambda, NAT Gateway, CloudFront, API Gateway,
  SQS, SNS, KMS, Secrets Manager, CloudWatch Logs, Bedrock, ELB, DynamoDB, ECS services, EKS node
  groups and S3. Capacity that autoscales in reality -- DynamoDB provisioned capacity, ECS task
  count, EKS node group size -- follows a damped curve at half the swing of request volume.
  **This is a behaviour change:** a scenario that does not opt out bills different quantities
  than it did before.
- **Storage grows instead of following the week.** S3 bucket bytes and CloudWatch Logs retained
  bytes grow by `storage_growth_pct_per_month` (3% by default) once per UTC day, with a small
  jitter, rather than swinging with weekday traffic.
- **The curve is tuned or switched off from the scenario.** The `demand:` block takes
  `enabled`, `weekend_factor`, `business_hours_utc`, `off_hours_factor`, `noise` and
  `storage_growth_pct_per_month`, plus per-resource-type `overrides` for the service families
  that behave differently. `demand: {enabled: false}` restores the previous flat behaviour
  byte-for-byte: every metered attribute keeps whatever its create or update path gave it. The
  keys and defaults are documented in `docs/scenarios.md`.
- **The curve is coarse and reproducible.** It is recomputed at most three times a UTC day --
  midnight, the business-hours start and the business-hours end -- so a resource gains at most a
  couple of extra billing intervals a day, not one per hour, and rendered hours stay piecewise
  flat. The multiplier is the product of a weekday/weekend factor, a business-hours/off-hours
  factor and a per-resource noise draw, floored at 0.05, and it moves the *quantity* on the
  resource rather than the rate. CUR 2.0, FOCUS and
  ground truth render the same interval ledger, so quantities, costs and the answer key agree by
  construction. Ground truth gains `state_change` records with `cause: "demand"`, which is what
  keeps per-event `cost_delta` values integrating exactly to the hourly checkpoints.
- **Scripted events still win for the hour they fire.** A scripted `update_*` event becomes the
  new baseline and the curve resumes from that level instead of compounding on top of it.
  `patterns` compile into scripted events and compose the same way, so a scenario that already
  encodes a weekly rhythm will show both effects layered.
- **No new columns, no schema change, no new CLI flag.** A scenario that pins exact flat
  per-hour quantities is unaffected once it sets `demand: {enabled: false}`.

### AWS Support plan fees

- **A scenario can now simulate an AWS Support plan fee**
  ([#59](https://github.com/danjellesma/curgen/issues/59)) with a top-level `support:` block:
  `plan` (`none`, `developer`, `business`, `enterprise_on_ramp` or `enterprise`), an optional
  `billing_account`, and `include_marketplace` / `include_credits`, both off by default. The block
  is opt-in: a scenario without it is byte-identical to before, and `plan: none` bills nothing
  either. CUR 2.0 gains one `Usage` row per billing period, billed to the billing
  account under `AWSSupportDeveloper`, `AWSSupportBusiness` or `AWSSupportEnterprise` with usage
  type `Dollar`, operation `Support`, quantity 1, `pricing_unit` `Dollar` and product family
  `Support`. No new columns; the pinned schema is unchanged. The charge period is the simulated
  part of the calendar month (`max(month start, run start)` to `min(next month, run end)`) while
  `bill_billing_period_*` stays the full calendar month.
- **The fee is monthly and computed on gross spend.** It is the greater of the plan's minimum
  ($29 Developer, $100 Business, $5,500 Enterprise On-Ramp, $15,000 Enterprise) or the marginal
  tiered percentage of the period's gross AWS charges -- taken before the scenario `discount` and
  before credits, excluding support itself so the fee cannot compound, and excluding Marketplace
  unless `include_marketplace: true`. Credits reduce the base only with `include_credits: true`,
  never below zero. Developer and Business are billed per account on that account's own charges;
  Enterprise On-Ramp and Enterprise aggregate every account under the same payer and bill the
  billing account. The fee is not prorated, so a partial month pays a full month's plan fee.
- **It composes with the other billing features.** A declared EDP or private-rate `discount` nets
  the support line like any other charge -- the gross `line_item_unblended_cost` stays the plan fee,
  the `*_net_*` columns are scaled, and one negative `EdpDiscount`/`PrivateRateDiscount` row follows
  it -- while the fee base stays gross, so the discount never moves the tier. Support sits outside
  the credit, refund and tax bases. Ground truth adds one `support_charge` record per billing period
  carrying the gross base, credits applied, fee base, tier breakdown, plan minimum and both the
  gross and net fee; hourly checkpoints exclude it, as they exclude the adjustments. FOCUS output
  is unchanged and carries no support charge. The schedules are AWS's legacy 2026 list prices in
  `SUPPORT_SCHEDULES` in `src/curgen/support.py`, and
  `scenarios/teaching/support_plans.yaml` shows an Enterprise plan on a payer family with a 5% EDP
  that nets the support line but not the fee base (gross base $158,515.20, fee $15,596.064, net
  $14,816.2608). Pinned by `tests/test_support.py` and `tests/test_support_output.py`.

### CUR 2.0 split cost allocation data, opt-in

- **CUR 2.0 can now attribute a container host's cost to its pods and tasks**
  ([#20](https://github.com/danjellesma/curgen/issues/20)). `output.split_cost_allocation` /
  `--split-cost-allocation` (off by default) renders one zero-cost `AmazonEKS` row per pod per
  vCPU and GB hour on an EKS node group, and one zero-cost `AmazonECS` row per task per vCPU and
  GB hour on an EC2 instance tagged `ecs-cluster`. The eleven `split_line_item_*` columns are
  filled on those rows -- parent resource, reserved/actual/split usage, split ratio, and the
  split/unused cost pairs for the unblended, net and public on-demand bases -- and flipped to
  `in_scope: true` in the pinned CUR 2.0 schema. `Σ(split + unused cost)` for one host hour equals
  that host hour's bill, so grouping by workload still totals the host's cost; the `net_` pair is
  read from the host's net effective cost, so a declared EDP or private-pricing discount lowers it
  without moving the gross pair, and `Credit`/`Refund`/`Tax` rows never enter the basis. Every cost
  and rate column on a split row is zero, so invoice totals, ground truth and FOCUS output are
  unchanged, and with the flag off the run writes the same rows, values and Parquet bytes as before
  (the eleven columns were already present as typed nulls; only their scope metadata changed).
  `manifest.json`'s `output` block gains `split_cost_allocation`. The `kubernetes` preset turns it
  on and gains a small ECS-on-EC2 batch fleet to demonstrate both host shapes; its header comment
  now says what managed node groups actually bill as (`AmazonEC2` `BoxUsage`, not `AmazonEKS`).
  Pod and task inventory is synthesized from the seed, and the known limits are documented: a
  node group is one aggregated parent, Fargate is not split, and split rows stay hourly under
  `--fidelity aggregated`.

### Credits, refunds and tax line items

- **A scenario can now declare credits, refunds and tax**
  ([#17](https://github.com/danjellesma/curgen/issues/17)), the three adjustments a real invoice
  carries beside its charges. Three new optional top-level lists:
  - `credits`: a USD balance applied to eligible AWS usage and recurring-fee charges, never to
    upfront fees or Marketplace rows. Applied day by day, soonest-expiring first, limited to the
    declared accounts and product codes, with the balance carried across billing periods.
  - `refunds`: a one-off negative charge on a declared account and product code, dated inside the
    run. An optional `resource_id` must be a resource that account billed under that product code,
    or the run fails with a clear error.
  - `tax`: a rate on the period's net charges per `(account, product code, billing entity)`, after
    credits and refunds; `billing_entity` is `AWS` (default) or `AWS Marketplace`, and several
    entries tax the same base independently.

  CUR 2.0 emits `Credit`, `Refund` and `Tax` line items, with `line_item_tax_type` populated on tax
  rows (that pinned column is now in scope) and `bill_bill_type` `Refund` on refund rows; FOCUS
  emits the `Credit`, `Adjustment` and `Tax` charge categories, with `ChargeFrequency` `One-Time`
  and every cost metric equal to the signed amount; ground truth adds the `billing_adjustment`
  record type. One shared function (`curgen.adjustments.compute_adjustments`) computes the money for
  all three from base costs each renderer keys the same way, so CUR 2.0, FOCUS and ground truth
  reconcile to the cent. Hourly checkpoints keep their meaning: their totals are charges *before*
  adjustments. Daily and aggregated fidelity reproduce the hourly adjustment rows exactly, and the
  `curgen run` summary's Spend is net of them while Top services ignores them. A scenario with none
  of the three lists takes the untouched fast path and produces byte-identical output. Pinned by
  `tests/test_adjustments.py`, and `scenarios/teaching/billing_adjustments.yaml` ships as the
  worked example.

### FOCUS service names follow the AWS product code, and daily rows are opt-in

- **FOCUS `ServiceName` now follows the AWS product code, as AWS's own FOCUS export does**
  ([#29](https://github.com/danjellesma/curgen/issues/29)). `FOCUS_SERVICE_INFO` /
  `focus_service_info` in `src/curgen/focus_metadata.py` are keyed by the value CUR 2.0 emits as
  `line_item_product_code` instead of by resource type, and that code is plumbed through
  `get_interval_focus_metadata`, the interval rows, `_build_sku_index`, `_commitment_service` and
  the commitment usage rows. **Compatibility change:** EBS volumes, NAT Gateways and EKS node
  groups are all billed under `AmazonEC2`, so their `ServiceName` / `ServiceCategory` /
  `ServiceSubcategory` are now `Amazon Elastic Compute Cloud` / `Compute` / `Virtual Machines`
  (previously `Amazon Elastic Block Store` / `Storage` / `Block Storage`, `Amazon Virtual Private
  Cloud` / `Networking` / `Network Connectivity`, and `Amazon Elastic Kubernetes Service` /
  `Compute` / `Containers`). `SkuId` is derived from the service name and `SkuPriceId` from
  `SkuId`, so both change on exactly those rows. Costs and quantities are unchanged. Marketplace
  rows and Savings Plan identity are unchanged. Anything that filters or joins on the old service
  names or SKU IDs needs updating.
- **FOCUS gains opt-in daily granularity**
  ([#29](https://github.com/danjellesma/curgen/issues/29)): `output.focus_granularity`
  (`"hourly"`, the default, or `"daily"`) and `--focus-granularity {hourly,daily}`, which implies
  `--focus` exactly as `--focus-version` does. It is independent of `--fidelity` /
  `cur.aggregation_enabled`, so neither setting changes the other's output. Daily rolls every
  one-hour charge period up to its UTC day -- usage, covered and unused commitment, hourly recurring
  fees and hourly Marketplace rows -- while one-off purchases, monthly fees and other rows longer
  than an hour pass through untouched. Daily totals equal hourly totals exactly. `manifest.json`'s
  additive `output` block gains `focus_granularity`: the effective value when FOCUS is written,
  `null` otherwise. Rows are still hourly by default.

### EDP and private pricing discounts

- **A scenario can declare a negotiated discount** ([#18](https://github.com/danjellesma/curgen/issues/18))
  with a top-level `discount:` block: `type` (`edp` or `private_rate`), a default `percent`,
  per-service overrides in `services`, and `include_marketplace` (off by default). CUR 2.0 keeps
  each charge at its gross `line_item_unblended_cost`, fills `discount_total_discount` and the
  `discount` map, makes every `*_net_*` column net of the discount, and adds one negative
  `EdpDiscount` or `PrivateRateDiscount` line item per discounted charge, so unblended and net
  totals agree. FOCUS follows the spec's discount handling: `BilledCost`, `ContractedCost` and
  `EffectiveCost` are reduced on the charge itself and `ListCost` stays at the public price, with
  no separate credit rows. RI and Savings Plan fees are discounted too. Scenarios without a
  `discount:` block produce byte-identical data files; `discount` and `discount_total_discount` are
  now in scope in the pinned CUR 2.0 schema. `scenarios/teaching/edp_discount.yaml` shows the
  shapes.
- **Discounts compose with credits, refunds and tax.** Both adjustment bases are the charge *after*
  the discount in every renderer: CUR 2.0's accumulator runs over the gross rows plus their negative
  discount rows, FOCUS nets each charge before folding it in, and ground truth applies the same rate
  per charge (commitment fees at their commitment's rate, Marketplace only with
  `include_marketplace`). A discount on an upfront `Fee` lowers the tax base but leaves the
  credit-eligible amount alone, and adjustment rows are never discounted themselves. Ground truth's
  hourly checkpoints still report the public-rate charges: only its `billing_adjustment` records use
  the after-discount base. Either feature alone is byte-identical to before the other existed.

### Manifest records the run's output configuration

- **`manifest.json` gains an additive `output` block**
  ([#42](https://github.com/danjellesma/curgen/issues/42)) recording the effective
  `ground_truth_enabled`, `cur` (`aggregation_enabled`, `hourly_window_days`, `compression`) and
  `focus_enabled` settings after CLI overrides, the `focus_versions` actually written (empty when
  FOCUS is off, even though the scenario config keeps `["1.5"]`), and the sorted run-relative
  `focus_files`. Consumers no longer need to glob `focus/data/BILLING_PERIOD=*/*.parquet` to tell
  whether `focus/` exists or which spec versions it holds. No existing manifest key is renamed or
  removed, so current consumers are unaffected.

### CUR compression is now configurable

- **`output.cur.compression` now selects the Parquet codec, and the codec appears in the CUR 2.0
  data-file name** ([#43](https://github.com/danjellesma/curgen/issues/43)). The key was
  accepted, validated, and then never read: `parquet_writer.py` took its own hardcoded default,
  so setting it changed nothing. It is now typed as the shared `ParquetCompression` literal, and
  an unknown codec fails at scenario load instead of reaching the writer. Data files are named
  `curgen-cur2-00001.<codec>.parquet` — the slot AWS fills with `snappy` — so the name stays
  honest whatever was written; the manifest needs no new field because its `dataFiles` entry
  follows the path. zstd-7 remains the default, so default output is byte-identical and the
  golden fixture is untouched. A latent `ParquetWriteSettings` bug would otherwise have crashed
  every snappy write: the settings object inherited zstd's level 7, which pyarrow rejects for
  snappy, so it now refuses a level for snappy, lz4 and uncompressed, and the new
  `settings_for_compression()` picks the level for each codec. Snappy's measured cost on the
  1,587,000-row workload is 5.5× the bytes for a 1.9× faster write, with scans a wash
  ([measurement](docs/benchmarks.md#snappy-vs-zstd--measured-2026-12-10)), so it is a
  compatibility choice for tooling that expects AWS's codec, not a size one. That measurement
  also corrects an older table whose scan column no longer reproduces and did not record its
  coverage ([#44](https://github.com/danjellesma/curgen/issues/44)). FOCUS is unchanged and
  always writes zstd-7 (#43). Verified by
  `tests/test_cur2_billing_periods.py::TestChosenCompression`, which asserts the snappy
  data-file name, the manifest's `dataFiles` entry, SNAPPY chunk metadata and costs matching the
  zstd run, plus the codec-typing, level and snappy round-trip cases in
  `tests/test_parquet_writer.py` and `tests/test_scenario_output_config.py`.

### Added

- **FOCUS output is version-selectable, and 1.5 is the new default.** A plain
  `curgen run --focus` now writes `focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_5.parquet`,
  not the old `.../curgen-focus-v1_4.parquet`; the manifest is `curgen-focus-Manifest-v1_5.json`.
  **Compatibility:** anything that pins the old `curgen-focus-v1_4.parquet` path must pass
  `--focus-version 1.4` or set `output.focus_versions: ["1.4"]`. Select versions with the
  repeatable `--focus-version VERSION` flag (it implies `--focus`; `--no-focus` still wins) or
  with the new `output.focus_versions` list (default `["1.5"]`, canonical order 1.4 then 1.5,
  meaningful only when `focus_enabled: true`). `--focus-version 1.4 --focus-version 1.5` writes
  both files and both manifests in every monthly partition from **one ledger expansion**; each
  requested version adds one Arrow table build and one file write, not another allocator pass.
- **FOCUS 1.5 adds four Conditional columns** — `AllocatedServiceName`, `CredentialId`,
  `PrincipalId`, `RequesterDetails` — for 69 pinned columns versus 65 in 1.4. Both versions
  populate 55 and leave the rest present-but-null (10 in 1.4, 14 in 1.5). There is no official
  changelog for the 1.5 column list yet, so the delta was established by diffing the published
  v1.4/v1.5 column lists. `curgen query` keeps a `focus` view pointing at the highest version
  present and adds `focus_v1_4` / `focus_v1_5` views for whichever files the run wrote.
  `curgen.schemas` now exposes `SUPPORTED_FOCUS_VERSIONS`, `focus_schema(version)` and
  `focus_in_scope_columns(version)`; `FocusObserver` takes `versions=[...]`.
- **Every CUR 2.0 row has a `line_item_line_item_description`**
  ([#25](https://github.com/danjellesma/curgen/issues/25)). Usage rows carry an AWS-style
  description built from the row's rate, unit and product attributes, such as
  `$0.096 per On Demand Linux m5.large Instance Hour` or `$0.08 per GB-month of General Purpose
  SSD (gp3) provisioned storage - US East (N. Virginia)`; before, only commitment rows had one.
  Commitment rows keep their text. Descriptions are computed once per distinct rate and usage
  type in each rendered chunk, not per row. Costs and row counts are unchanged.
- **Seven scenario templates in `scenarios/templates/`**: `blank`, `steady_estate`,
  `anomaly_testbed`, `business_hours`, `organization`, `churn` and `rightsizing`. Each is a
  commented starting point saying what it models and which keys to change first. Every one runs
  cleanly under `--strict`, and the `anomaly_testbed` cost deltas are measured from a run, both
  checked by `tests/test_templates.py`.
- **`curgen new` lists the templates; `curgen new TEMPLATE [PATH]` copies one to edit.** It works
  from an installed package, where there is no `scenarios/` directory to copy by hand, and
  refuses to overwrite a file without `--force`. The list is generated into
  `docs/reference/templates.md`.
- **A guide, "Run and customize a scenario"** (`docs/guides/running-scenarios.md`): running
  scenario files, overriding a run from the command line, `--strict` and `-q` in scripts,
  common edits, and checking that a change landed.
- **AWS Marketplace subscriptions** ([#21](https://github.com/danjellesma/curgen/issues/21)). A
  scenario's new `marketplace_subscriptions:` block declares hourly or monthly subscriptions.
  CUR 2.0 bills them under `bill_billing_entity = "AWS Marketplace"`, with the seller as
  `line_item_legal_entity`, the listing's product code and a `product_name` key in the `product`
  map. Hourly subscriptions are `Usage` rows and monthly ones are `Fee` rows. No Reserved Instance
  or Savings Plan ever covers them. FOCUS renders them with the seller as `ServiceProviderName`
  (`Usage` or recurring `Purchase`). Ground truth records subscription starts and cancellations,
  monthly `marketplace_charge` events and a per-hour `marketplace_cost`. The new
  `teaching/marketplace.yaml` scenario shows them next to an under-used Savings Plan. Runs without
  subscriptions are byte-identical.

### Changed

- **Bundled pricing refreshed to the AWS offers published through 2026-12-11, and slimmed**
  (schema `2.2.0` → `2.4.0`, price-effective `2026-12-01`), taken through the normal import gates.
  No existing price changed, so the bundled scenarios and both golden fixtures are unchanged. The
  snapshot shrinks from 5.7 MB to 4.9 MB.
  - **Windows EC2 is priced from a per-type premium.** The new top-level
    `platform_premiums.ec2.Windows.Shared` holds one USD/hour premium for each of 871 instance
    types. CURGen adds it to the Linux/Shared `hourly_price`, so it holds in every region. It is the
    type's most common Windows − Linux difference: 229 of 14,928 region rates differ from it, all
    in previous-generation families and `*-flex` types. A type with no premium (Graviton, `mac`,
    `t1.micro`) keeps the Linux rate and records a fallback.
  - **Bedrock exports a curated model set** (CloudCostDB request CG-29) of 23 models from 11 vendors:
    current large and small models, plus those the bundled scenarios use, instead of every
    model on the offer. A scenario that names another model falls back with a diagnostic.
  - The refresh adds 311 EC2 and 108 RDS `db.r9g` rates. The SQL Server EE omissions widen to the
    `m8id`/`r8id` classes, which sell only licence-excluded rows. Oracle EE `db.m8i.96xlarge` is no
    longer in the offer for `eu-west-1`/`eu-west-2`. Commitments were refreshed to the same offers
    (978,584 rows).
- **Zonal resources spread across the region's real Availability Zones**
  ([#24](https://github.com/danjellesma/curgen/issues/24)). Every zonal product (EC2, EBS, RDS,
  ElastiCache, OpenSearch, Redshift) used to bill in `<region>a`; each resource now takes a zone
  from its own resource ID, so the placement is fixed by the seed and the estate is spread across
  the region's zones. A scenario can pin a zone per baseline resource group or per scripted event
  with the new `availability_zone` key (it must be a zone of that region), which is also how a
  zonal Reserved Instance is made to cover the instances it is meant to cover —
  `teaching/reserved_instances.yaml` pins its c5 launch events to `us-east-1a`. No resource IDs,
  random draws, prices or row counts change; `line_item_availability_zone` and which zonal RIs
  cover which usage do. Inter-AZ data transfer is still not inferred from the placement; it is
  billed only when a scenario declares a flow
  (see [above](#scenario-declared-inter-az-data-transfer)).
- **CloudFront line items use the CUR 2.0 edge-usage spelling**: `line_item_usage_type` is now
  `US-Requests-Tier2-HTTPS` / `US-DataTransfer-Out-Bytes`, with the edge-geography prefix
  (`US-`, `EU-`, `JP-` ...) of the rates the region uses, and `line_item_operation` is `GET`,
  as in real CUR 2.0 data, instead of the unprefixed names with `GetDistribution`. Prices,
  quantities and units are unchanged.
- **`make test` (and so `make all`) runs in parallel** with `pytest -n auto --dist worksteal`,
  as `make ci` already did. It used to run the whole suite, slow tests included, in one process
  on one core. `make test-serial` keeps the single-process run for debugging, and
  `make test-parallel` is now an alias of `make test`. Determinism is still checked inside each
  test (same seed, same bytes), so running in parallel does not weaken it.
- **CUR 2.0 rendering is faster, with byte-identical output.** The `product` map column is
  built by gathering by index instead of `pl.concat_list` over one `when/then` per attribute
  (about 5x faster for that column, which was the largest rendering cost), and constant
  columns are built with `pa.repeat` instead of converting a Python list per chunk.
- **The 10K scale tests simulate once instead of twice.** The time and memory tests share one
  run in a child process. The 2 GiB ceiling is now checked against that process's peak RSS
  rather than `tracemalloc`, which roughly tripled the run time and could not see Arrow or
  Polars buffers. RSS counts them, so the check is stricter than before.
- **EC2 on-demand is priced by operating system and tenancy** when the snapshot carries a
  `platform_premiums` entry for the instance type; the premium is added to the Linux/Shared rate.
  Without one, the Linux/Shared rate is used and recorded as a pricing fallback (previously every
  platform was silently billed at the Linux rate).
- **EBS line items now bill under `AmazonEC2`, as in AWS.** EBS storage, provisioned IOPS and
  provisioned throughput rows carry `line_item_product_code = AmazonEC2` and product family
  `Storage` (EC2 instance rows stay `Compute Instance`), so a product-code rollup no longer
  splits EC2 spend in two. Usage types, prices and FOCUS output are unchanged.
- **Default resource names read like a real team's**: when a scenario leaves a resource unnamed, the
  generated name now comes from a small list of service-ish words (`payments-fn-1a2b3c`,
  `catalog-assets-1a2b3c`, `/aws/lambda/orders-handler-1a2b3c`) instead of the generator's own
  vocabulary (`baseline-fn-…`, `stochastic-db-…`, `waste-db-…`, `/aws/curgen/log-…`, `curgen-api-…`).
  Only the names change: the seeded random draws are identical, so determinism is unaffected.
- **Components with no usage write no rows.** gp3 IOPS and throughput at the free baseline, RDS
  backup inside the free allowance, NAT Gateway bytes with no traffic, idle Lambda request rows
  and similar zero-quantity components no longer appear as $0 rows; AWS writes no CUR row for
  usage that did not happen. About 30% of the rows in a typical preset were such rows. Costs are
  unchanged, and zero-cost rows that have real usage are kept.
- **Preset account IDs look like real AWS accounts, and the multi-account workload presets have a
  management account.** IDs in `scenarios/presets/` are now random 12-digit values instead of
  obvious sequential ones, and `startup`, `serverless`, `kubernetes` and `data-platform` each gain
  a dedicated management (payer) account, so their member accounts bill through one payer.
  `small`, `cost-spike` and `ai-app` also gain their own management account.
- **EC2 instance hours carry the platform operation code.** `line_item_operation` is
  `RunInstances:0002` for Windows, `RunInstances:0010` for RHEL and `RunInstances:000g` for SUSE,
  as AWS bills them; Linux is unchanged at `RunInstances`, so bundled scenarios do not change.

### Fixed

- **`docs/scenarios.md` corrections.** `modify_instance_type` only accepts a stopped instance; it
  does not stop and start it for you. Only an account's first region is used.
- **Exit code 2 is now documented**: bad usage, or an unknown preset or template name.
- **Stochastic EC2 churn skips instances that are mid-transition.** A churn draw no longer targets
  an instance that is already stopping, so a run no longer emits a spurious `terminate_instance`
  warning and a no-op event; such draws count as skipped.

## [0.5.0] - 2026-12-08

### Added

- **Reserved Instances and Savings Plans are modelled end to end.** EC2 (including `operating_system` and `tenancy` attributes and non-size-flexible platform rules), RDS (with engine matching and Multi-AZ 2x normalization), ElastiCache (Redis/Memcached), OpenSearch and Redshift Reserved Instances, plus Compute and EC2 Instance Savings Plans, are priced from the bundled `pricing/aws_commitments.parquet` artifact (refreshed with `make import-commitments-pricing`). **101 of the 131 CUR 2.0 columns are now in scope.**
- **CUR 2.0 renders the full commitment line-item set** — `DiscountedUsage`, `Fee`, `RIFee`, `SavingsPlanCoveredUsage`, `SavingsPlanNegation`, `SavingsPlanUpfrontFee` and `SavingsPlanRecurringFee` — with AWS's precedence (zonal RI, regional RI, EC2 Instance SP, Compute SP), owner-first payer sharing, and daily commitment aggregation under `--fidelity aggregated` (allocation stays hourly; only rendering rolls up, and `RIFee` stays monthly).
- **FOCUS v1.4 now populates 55 of its 65 pinned columns.** Commitment-aware runs carry `Usage` and `Purchase` charge categories, `Standard` and `Committed` pricing categories, and `Used` and `Unused` commitment statuses; Billed, Effective and List cost reconcile to the CUR 2.0 totals. Vendor-neutral SKU identity, billing and sub-account names, host provider, invoice detail IDs, contracted and list unit prices, region display names, availability zones, resource names and charge descriptions are populated too. `ChargeClass` remains null because CURGen models no corrections.
- **Ground truth records commitment lifecycles.** Purchases and expirations appear as their own events, and `hourly_checkpoint` gains eight commitment fields: `total_on_demand_cost`, `total_amortized_cost`, `total_billed_cost`, `commitment_savings`, `ri_utilization_pct`, `sp_utilization_pct`, `ri_coverage_pct` and `sp_coverage_pct`.
- **Four teaching scenarios** — `teaching/reserved_instances.yaml`, `teaching/savings_plans.yaml`, `teaching/consolidated_commitments.yaml` and `teaching/commitment_anomalies.yaml` — demonstrate RI and SP accounting, payer sharing, and three labelled commitment anomalies.
- **FOCUS output streams into monthly partitions like CUR 2.0.** Output is written one calendar month at a time to `focus/data/BILLING_PERIOD=YYYY-MM/` with a per-month manifest under `focus/metadata/...`; `curgen query` registers every partition as one `focus` view. The renderer uses the shared windowed hourly expansion and Arrow chunk builder, so peak memory no longer scales with the whole run. Measured on `scale/10k_resources` (full hourly, no ground truth): CUR-only 25.2 s and 1.37 GB peak RSS (13.8 MB, 1,577,000 rows); CUR + FOCUS 57.0 s and 1.37 GB peak RSS (FOCUS 10.4 MB, 1,577,000 rows in one `BILLING_PERIOD=2024-01` partition). Rendering FOCUS costs CPU, not memory; the old 4.55 GB figure is retired. FOCUS remains always hourly.
- **A golden FOCUS regression fixture.** `tests/golden/focus/` holds a run of
  `teaching/reserved_instances.yaml` that covers every FOCUS charge shape, with a reviewable
  `focus_summary.json` sidecar. `make focus-check` runs it alongside the FOCUS conformance,
  reconciliation and partition suites.

### Changed

- **FOCUS v1.4 output is no longer experimental.** It stays opt-in (`--focus`). The Output
  Format Spec gains a [Known gaps](docs/OUTPUT_FORMAT_SPEC.md#known-gaps) section listing what it
  does not model and why each unpopulated column is null.

- **Minimum Python is now 3.12, down from 3.14.** `requires-python` is `>=3.12`, with 3.12 and
  3.13 classifiers added. The one piece of 3.14-only syntax, an unparenthesised multi-type
  `except` clause (PEP 758) in `curgen/pricing.py`, is parenthesised; no module relies on PEP
  649's lazy annotations. The mypy and ruff targets, `.python-version`, the version requirement in
  the README, CONTRIBUTING and docs, and `uv.lock` are updated. The suite is green on CPython
  3.12, 3.13 and 3.14. Python 3.11 remains unsupported: the committed golden files encode 3.12's
  compensated `sum()` (gh-100425), which 3.11 does not reproduce.
- **The project moved to [danjellesma/curgen](https://github.com/danjellesma/curgen).** The docs are now at <https://danjellesma.github.io/curgen/>, and the package metadata, links and docs point there. The old `AOTCLabs/curgen` repository is archived.
- The Output Format Spec moves to **3.9**.
- **RDS Multi-AZ line items use AWS's Multi-AZ usage types.** Instances bill
  `Multi-AZUsage:<class>` instead of `InstanceUsage:<class>`, and storage and provisioned IOPS
  bill the `RDS:Multi-AZ-*` names (`RDS:Multi-AZ-GP3-Storage`, `RDS:Multi-AZ-PIOPS`, ...).
  Prices, quantities and Reserved Instance coverage are unchanged, and Multi-AZ DB clusters
  remain unmodelled (fixes #23).

### Fixed

- **Lambda is billed from each function's invocation rate and average duration, not a flat
  rate.** `LambdaResource` gains `invocations_per_hour` (default `1000`) and `avg_duration_ms`
  (default `100`), both part of the billing-interval key in
  `curgen.billing_interval.extract_billing_key` and threaded through `curgen.expansion` and
  `GroundTruthObserver` into `PricingLoader.price_lambda`, so CUR 2.0, FOCUS and ground truth
  agree hour by hour. `invoke_functions` updates those attributes, splits the billing interval
  via `_record_billing_change` and notifies ground truth instead of being a silent no-op;
  `create_functions` and baseline `lambda` resources accept `invocations_per_hour` (or
  `invocation_count`) and `avg_duration_ms`. The `serverless` preset varies invocation rates and
  durations across weekday business hours, and its monthly spend rises from `$15,000` to
  `$18,000`.

## [0.4.0] - 2026-12-06

### Breaking

- **CUR 2.0 is partitioned by calendar-month billing period**, in the AWS export layout. `cur2/curgen-cur2.parquet` is replaced by `cur2/data/BILLING_PERIOD=YYYY-MM/` files, with a per-month manifest under `cur2/metadata/`. A row belongs to the month its usage starts in, billing period dates are calendar-month bounds, and invoice IDs are per month (`curgen-<seed>-<YYYYMM>`).
  - Read the files listed in the manifests (or every `cur2/data/**/*.parquet`).
  - Turn off Hive partitioning (for example `hive_partitioning=false` in DuckDB, or `partitioning=None` in pyarrow) to keep the 131-column schema. Otherwise a `BILLING_PERIOD` column is added. `curgen query` handles both layouts.
- **CloudTrail and inventory output are removed.** The `--with-cloudtrail` and `--with-inventory` flags and the `output.cloudtrail` and `output.inventory` scenario keys are gone. Scenarios that still set them fail validation.
- **`manifest.json` no longer includes a placeholder `expected_delta`.** Each `expected_cost_changes[]` entry carries `hour`, `action` and `expected_delta_source: "ground_truth/*.jsonl"`. Per-event costs are read from the ground-truth stream.
- **Python API:** `CUR2Observer.invoice_id` and `FocusObserver.invoice_id` are now methods that take the billing period start.

### Added

- **Presets.** `curgen presets` lists ready-made companies and workloads, from `solo` to `enterprise`, plus `serverless`, `kubernetes`, `data-platform`, `cost-spike` and `ai-app`. `curgen run --preset NAME` runs one.
- **Amazon Bedrock simulation.** Bedrock endpoints can be created, updated and deleted as scripted events, with Bedrock line items in CUR 2.0 and FOCUS and ground-truth costing. The bundled pricing data includes Bedrock. The `ai-app` preset models a generative AI application on Bedrock alongside EC2, S3, RDS, DynamoDB, OpenSearch and Lambda.
- **`--days` and `--start`** override a scenario's duration and start date. Events past a shortened end are dropped and counted.
- **Live status line and a run summary.** Terminals show one in-place status line; `--no-progress` turns it off. The end-of-run summary reports phase timings, row count, size on disk, spend and top services.
- **`-q`** prints only the output path.
- **FOCUS v1.4 output** with `curgen run --focus` (or `--no-focus`, or `output.focus_enabled` in a scenario). It is off by default, is written to `focus/`, and is rendered from the same ledger as CUR 2.0, so CUR output does not change. `curgen query` exposes it as the `focus` view.
- **Ground truth can be turned off** with `--no-ground-truth` or `output.ground_truth_enabled: false`. The run then skips the answer key and omits `ground_truth/`. CUR output is byte-identical either way.
- **Run diagnostics.** Logging goes to stderr, controlled by `-v` and `-q`. Scripted events that match no resources, and pricing lookups that fall back to a default, are warned about once and recorded in a `diagnostics` block in `manifest.json`. `--strict` exits with code 3 if any are present; output is still written.
- **`diagnostics.refused_actions`** in `manifest.json` records selected resources that an action declined to change, such as a capacity update on a `PAY_PER_REQUEST` table. The run summary shows them, and `--strict` treats them as a failure.
- **ELB usage billing.** Load balancers are billed by LCU-hours as well as the fixed hourly rate. The `update_load_balancers` action changes capacity mid-lifecycle.
- **More lifecycle actions.** RDS gains `stop_rds_instances` and `start_rds_instances`. SNS, SQS, NAT Gateway and Secrets Manager gain `update_*` actions that change their usage volume mid-lifecycle.
- **Consolidated billing.** An account can name a `payer_account_id`. CUR 2.0 and FOCUS then report the payer separately from the member account. Standalone accounts are unchanged.
- **Teaching scenarios** `multi_region.yaml` (the same workload priced in two regions) and `consolidated_billing.yaml` (one payer and three members).
- **Generated reference documentation** under `docs/reference/` covers CLI flags, actions, selectors, pricing and output columns, generated from the source. The pricing schema is published at `pricing/aws_pricing.schema.json`.
- **Documentation site** built with Zensical, with a GitHub Pages workflow. The README is now a short quick start.
- **Contributor and security docs:** `CONTRIBUTING.md`, `SECURITY.md` and `CODE_OF_CONDUCT.md`.

### Changed

- **Bundled pricing covers every exported service in 36 regions.** Previously most services were priced only in `us-east-1` and fell back to a flat `$0.10/hr` default elsewhere. Prices are on-demand list prices. Savings Plans, Reserved, Spot, negotiated rates and credits are not modeled. Each offer carries its publication date in the `provenance` block, and deliberate gaps are listed under `provenance.omitted`.
- **CUR 2.0 and FOCUS emit real line items.** Each resource-hour is now one row per line item (for example RDS instance, storage, IOPS and backup; DynamoDB RCU, WCU and storage), with real usage amount, pricing unit and operation fields. Totals per resource-hour are unchanged, but row counts go up.
- **FOCUS `BillingPeriodStart`, `BillingPeriodEnd` and `InvoiceId`** follow the CUR row's calendar month and per-month invoice.
- **CUR rendering uses about half the peak memory** on large scenarios (for example 1856 MB to 1003 MB on `scale/10k_resources`). The output Parquet is byte-identical.
- **`--fidelity aggregated` works.** Usage older than `output.cur.hourly_window_days` is rolled up to one row per day, and daily totals equal hourly totals. `--fidelity` now defaults to unset, which defers to the scenario, and `output.cur.aggregation_enabled` defaults to `false`. Output changes only for scenarios that opt in.
- **Selectors are scoped to the action's resource type** before `count` applies. For example, an ECS action no longer takes non-ECS resources. A selector that matches only other types is a zero-match event. Output changes for `scale/large_multi_service` and `production_realistic_full`, and three scenario authoring errors that this exposed are fixed.
- **Stricter scenario validation.** Unknown selector keys fail at load time with a did-you-mean suggestion. Scripted events and anomalies at or past `duration_hours` are rejected at load time. They previously loaded and then never fired. Patterned events past the end are skipped with a warning.
- **CLI completion summary** reports real scheduled, executed and matched-nothing event counts. The header and `--dry-run` no longer print settings that nothing reads.

### Fixed

- **FOCUS billed the partial hour in which a resource launched**, producing one extra row per launch. FOCUS now uses the same hourly anchor as CUR 2.0 and ground truth.
- **In-place updates keep billing.** DynamoDB capacity updates, EKS node-group scaling, ElastiCache and OpenSearch modifications, and API Gateway updates previously dropped a whole hour of CUR cost. Those resources now bill through the update, so CUR cost rises for scenarios that use these actions.
- **Ground-truth `cost_delta` records reconcile with the hourly checkpoints.** Fixed cases include `modify_volumes` recording zero where cost rose, a spurious negative cost during EKS, OpenSearch and ElastiCache scaling, and ECS billability changes that were never recorded.
- **`mid_size_saas/dynamodb_capacity_explosion`** now selects the provisioned production tables it describes. Scenario annotations for it and for `saas_startup/forgotten_test_rds` are corrected.
- **Installed package failed on first run.** A wheel installed outside a checkout could not find its bundled pricing and schemas. Data is now resolved from the `CURGEN_DATA_DIR` environment variable, then the packaged data, then the repository root.
- **`curgen query` runs in UTC.** Timestamps and `date_trunc` buckets no longer shift with the host's timezone.
- **Baseline resources** no longer log spurious `unexpected state` warnings. Stochastic draws with no eligible target are counted in the summary instead.
- **Published SQL examples** used columns that do not exist. They are corrected.
- **Documentation errors** corrected, including the output layout (`output/<scenario>_<UTC timestamp>/`), the CLI options table (`--strict`, `-v`, `-q`), `--fidelity` (previously described as a working feature), and the ground-truth `resource_type` value (`ec2`, not `ec2_instance`).

### Removed

- **CloudTrail and inventory observers** and their CLI flags and scenario keys. See Breaking above.
- **`run_validation.sh`**, superseded by `make all` and `make ci`.
- **`--parallel`.** Observers are pure Python sharing the GIL, so it measured no faster than a serial run.
- **Twelve baseline services** from `BaselineResource`. They remain fully usable through `scripted_events`. The `old_snapshots` and `untagged_resources` baseline types are removed. They previously validated but silently produced nothing, and now raise an error.

## [0.3.0] - 2026-02-17

### Added

- EC2 instance type modification (stop, change type, start).
- A full-lifecycle test scenario that exercises all nine resource types (EC2, EBS, ELB, Lambda, DynamoDB, EKS, ECS, ElastiCache and OpenSearch).
- A production-realistic, seven-day multi-service scenario, plus 1K and large multi-service scale scenarios.
- CLI `--seed` and `--cur-format` flags.
- ElastiCache create, delete and modify actions in scenario validation.

### Changed

- All output goes to a single `output/` directory.
- Scripted events are indexed by hour for faster lookup.

### Fixed

- Thread safety of ground truth in parallel mode.
- A race condition and memory leak in parallel observer futures.
- A determinism bug in indexed world state initialization.

## [0.2.0] - 2026-02-04

### Added

- Enterprise scale documentation.
- Output format specification v2.0, covering the Parquet schema.

### Changed

- Output files are gzip-compressed.
- The README covers CLI options, scale characteristics and Makefile usage.

### Fixed

- Type-checking issues in the test suite.
- `--parallel` is wired through to the director.

## [0.1.1] - 2026-02-03

### Added

- Indexed world state, with O(1) lookups by state and by type.
- Parquet CUR output with zstd compression.
- Time-based aggregation: hourly detail for recent data, daily summaries for older data.
- Parallel observer execution.
- 10K, 50K and 100K resource scale scenarios.
- CLI `--fidelity`, `--parallel` and `--dry-run` flags.
- Services: CloudFront, CloudWatch Logs, KMS, API Gateway REST APIs and Secrets Manager.

### Fixed

- Deterministic CloudTrail IDs.

## [0.1.0] - 2026-02-02

### Added

- Initial release.
- A SimPy-based discrete-event simulation with a director-observer design.
- Services: EC2, EBS, ELB, Lambda, DynamoDB, EKS, ECS, ElastiCache, Redshift, OpenSearch, RDS, S3, SNS, SQS and NAT Gateways.
- Outputs: CUR (CSV), ground-truth JSONL with expected cost deltas, and a run manifest.
- Teaching, attribution and scale scenarios.
- Offline operation with bundled pricing data.

[Unreleased]: https://github.com/danjellesma/curgen/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/danjellesma/curgen/releases/tag/v0.10.0
[0.9.0]: https://github.com/danjellesma/curgen/releases/tag/v0.9.0
[0.8.0]: https://github.com/danjellesma/curgen/releases/tag/v0.8.0
[0.7.0]: https://github.com/danjellesma/curgen/releases/tag/v0.7.0
[0.6.0]: https://github.com/danjellesma/curgen/releases/tag/v0.6.0
[0.5.0]: https://github.com/danjellesma/curgen/releases/tag/v0.5.0
[0.4.0]: https://github.com/danjellesma/curgen/releases/tag/v0.4.0
