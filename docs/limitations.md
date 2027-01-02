# Limitations

If you are validating billing logic, these are the places where CURGen's output will differ from a
real CUR.

## What is simulated

CURGen simulates 25 AWS services: EC2, EBS, ELB, Lambda, DynamoDB, EKS, ECS, ElastiCache, Redshift,
OpenSearch, RDS (including Aurora), S3, SNS, SQS, NAT Gateway, CloudFront, CloudWatch (custom metrics,
alarms, dashboards, API requests and Logs), KMS,
API Gateway, Secrets Manager, Amazon Bedrock, Amazon SageMaker, Amazon Athena, AWS Glue, and Amazon VPC
(public IPv4 addresses, interface endpoints and Transit Gateway).

Lifecycle depth varies by service. [Actions](reference/actions.md) lists what each one supports.

## Cost model

- **Reserved Instances and Savings Plans are modelled across compute, database and analytics.**
  EC2, RDS (including Multi-AZ 2x normalization), ElastiCache (Redis and Memcached), OpenSearch
  and Redshift RIs, DynamoDB reserved capacity, and Compute and EC2 Instance Savings Plans appear
  in CUR 2.0, FOCUS and ground truth, including cross-account sharing, expiry, EC2 OS and
  tenancy matching, and daily aggregation.
- **Convertible RI exchanges follow AWS's value rule.** An
  [exchange](scenarios.md#exchanging-convertible-reserved-instances) returns the smallest count
  worth at least as much as what is given up, charges a true-up when the upfront value rises, and
  keeps the end date. Remaining value is counted in whole hours and is priced at the rates the
  bundled snapshot has now, not those of the day the old reservation was bought. AWS does not
  publish how an exchange appears in CUR 2.0: that the true-up is an upfront `Fee` row, that the
  old reservation ends in the period of the exchange, and that `reservation_modification_status`
  stays `Original` are CURGen's reading. **Not modelled:** splitting a reservation to exchange
  part of it, changing the term except by a merge, and modifying a Standard or Convertible RI
  without an exchange.
- **EC2 capacity reservations are open On-Demand Capacity Reservations.** AWS does not document
  every matching rule, so CURGen picks: the earliest reservation fills first, the instance launched
  first takes a free place, and reducing a reservation below the capacity in use releases the
  instances launched last. When a commitment can cover both, running instances are served before
  unused capacity. A reservation is active, and billed, from the hour it is created. **Not
  modelled:** targeted reservations, reservations shared between accounts, future-dated
  reservations and their minimum commitment, end dates, Capacity Blocks, Dedicated tenancy, and
  the capacity EKS node groups and ECS hosts would use.
- **Amazon VPC charges exist only when a scenario asks for them.** AWS bills the public IPv4
  address of an EC2 instance, an internet-facing load balancer or a public NAT gateway. CURGen does
  not add one to those resources: declare each address with
  [`create_public_ipv4_addresses`](scenarios.md#amazon-vpc-networking). Each is modelled as an
  Elastic IP address. **Not modelled:** VPN connections, VPC Lattice, IPAM, Gateway Load Balancer
  endpoints, VPC peering, and Transit Gateway attachments other than VPCs (VPN, Direct Connect,
  peering and Connect).
- **A Transit Gateway bills the accounts attached to it, not its owner.**
  [AWS](https://aws.amazon.com/transit-gateway/pricing/) bills attachment hours to the owner of the
  attached VPC, and data processing to the owner of the VPC that sends the traffic. `gb_per_hour`
  on an attachment is therefore the traffic its own VPC sends; nothing is billed for what it
  receives, and CURGen does not follow traffic to its destination.
- **Some Amazon VPC details are assumptions.**
  - Resource IDs are full ARNs (`elastic-ip/`, `vpc-endpoint/` and `transit-gateway-attachment/`),
    and an attachment's ARN names the account of its VPC.
  - An address's `line_item_operation` is `AssociateAddressVPC` in use and `AllocateAddressVPC`
    idle, the values AWS gives for Elastic IP addresses in its
    [public IPv4 usage guide](https://aws.amazon.com/blogs/networking-and-content-delivery/identify-and-optimize-public-ipv4-address-usage-on-aws/).
  - Addresses bill in whole hours, like everything else in a run.
    [AWS](https://aws.amazon.com/vpc/pricing/) bills them by the second, with a 60-second minimum.
  - `line_item_availability_zone` is null. An interface endpoint has one row for its hours in all
    its zones, with the number of zones as the quantity.
  - A VPC can attach to a Transit Gateway that is still being created in the same hour, so a
    scenario can declare both at once.
- **EBS snapshots store the size the scenario gives them.** CURGen does not track blocks, so a
  snapshot keeps its size when an earlier one is deleted or archived. On AWS the next snapshot takes
  over the data it still needs, so the cost falls by less. Creating, archiving and restoring take
  effect at once, where AWS takes up to 72 hours to archive or restore. A temporary restore cannot
  be extended or made permanent.
  Usage types, units and descriptions follow AWS's price list, with its us-east-1 wording in every
  region. The list leaves the operation blank on all four charges. It is `CreateSnapshot` on
  `EBS:SnapshotUsage`, which is an assumption, and empty on the three archive charges, where AWS's
  bill may name one. Two more assumptions: the resource ID has the form of AWS's
  [snapshot ARN](https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazonec2.html),
  which has no account ID, and the early-delete charge counts a month as 720 hours, as in
  [AWS's example](https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-archive-pricing.html).
  **Not modelled:** fast snapshot restore, the EBS direct APIs, copies to another region or account,
  Data Lifecycle Manager, the recycle bin, and snapshots of RDS databases.
- **DynamoDB reserved capacity covers Standard tables only.** It is bought in blocks of 100 read or
  write capacity units for a region and shared across the payer family. On-demand tables,
  Standard-Infrequent Access tables, storage and global table replication are never covered.
- **A DynamoDB table keeps the class it was created with.** `table_class: STANDARD_IA` bills AWS's
  `IA-` usage types at their own rates for capacity, on-demand requests and storage. No action
  switches an existing table between classes. Indexes, backups, streams, vector search and bulk
  import are not modelled for either class.
- **EC2 Spot prices are declared by the scenario, not real AWS prices.** The bundled price snapshot
  has no Spot prices, so a scenario using Spot must state its discount in a
  [`spot`](scenarios.md#spot) block; there is no default. Spot spend is never covered by a
  commitment but stays in the coverage denominator, so it lowers coverage percentages, as Fargate
  Spot does. FOCUS marks EC2 Spot as `Dynamic`, with the On-Demand price as its
  list price, but still marks Fargate Spot as `Standard`.
  **Not modelled:** random interruptions, AWS's partial-hour billing for interruptions, Spot Fleet,
  and Spot capacity for EKS node groups or ECS.
- **The Spot zone suffix is approximate.** The operation's
  [`:SVnnn` suffix](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/billing-info-fields.html)
  is numbered from the Availability Zone letter, which AWS does not guarantee.
- **AWS's Cloud Intelligence Dashboards queries are tested, in DuckDB rather than Athena.** A test
  runs 14 of AWS's dashboard views on CURGen output and fails on blank columns or wrong totals. It
  does not deploy a dashboard. Columns for SageMaker Savings Plan savings, S3 requests, Arm Lambda
  functions and magnetic EBS volumes stay blank or zero, because CURGen does not generate that usage.
- **SageMaker covers instance hours only.** Endpoints, notebook instances, and training, processing
  and batch transform jobs bill at On-Demand rates. Hours are whole, where AWS bills by the second.
  An update to an endpoint bills the new instances from the hour of the request, without the overlap
  AWS has while it replaces them. Changing a notebook instance's type takes no time. Line item
  descriptions use AWS's us-east-1 wording in every region, where AWS's own varies.
  **Not modelled:** ML storage volumes (AWS charges for the disk of endpoints, jobs and notebook
  instances, and keeps charging for a notebook instance's while it is stopped), SageMaker Savings
  Plans, endpoint auto scaling, endpoints with several variants, serverless and asynchronous
  inference, managed Spot training, training plans, warm pools, data processed by endpoints, Studio
  and HyperPod.
- **EDP and private-pricing discounts are a scenario-level rate.** A scenario may declare a
  default percentage off every service's public rate, per-service overrides, and whether it reaches
  AWS Marketplace spend. CUR 2.0 keeps the gross in `line_item_unblended_cost` and adds the discount
  as its own negative line item; FOCUS reflects it as reduced pricing inside the charge, so
  `BilledCost`, `ContractedCost` and `EffectiveCost` are net of the rate while `ListCost` stays the
  public price. Both renderers' totals agree; per-row `BilledCost` vs `line_item_unblended_cost` does
  not. Without a declared `discount`, every `line_item_net_*`, `reservation_net_*`,
  `savings_plan_net_*` and `split_line_item_net_*` column is null. Credits, refunds and tax declared alongside a discount apply to the after-discount charge,
  and so does split cost allocation: a split host hour's `net_` figures are net of the rate while its
  gross figures are not.
  Ground truth's hourly checkpoints stay at the public rate, as they do before credits and tax;
  only its `billing_adjustment` records are computed from the after-discount base.
  **Not modelled:** tiered or service-specific agreement terms, a discount applied
  retroactively to a closed billing period, and private offers that apply to Marketplace charges
  only.
- **Split cost allocation is opt-in and approximate.** With
  `output.split_cost_allocation` (or `--split-cost-allocation`) CUR 2.0 gains zero-cost
  `AmazonEKS`/`AmazonECS` rows that divide an EKS node group's or an ECS-on-EC2 host's cost across
  the pods or tasks that ran on it, with operation `EKSPod-EC2` or `ECSTask-EC2`. Off by default, and its limits matter: the pod and task
  inventory is synthesized from the seed rather than simulated, a node group is one aggregated
  parent row (so an EKS pod's parent is the node-group ARN, never an `i-…` ID), ECS hosts are only
  EC2 instances tagged `ecs-cluster`, Fargate tasks are not split at all (AWS bills them as their
  own rows), vCPU and memory are weighted 9:1 and memory is estimated from the instance type name,
  the host's unallocated cost is spread back over its workloads rather than reported once, a host
  hour with no workload on it emits no rows at all (that hour stays on the host's own line item,
  so it is unattributed), and the rows stay hourly under `--fidelity aggregated` (reconcile at the
  day level there). The split divides the host hour's **amortized (effective) cost**, so a
  covering Reserved Instance or Savings Plan is carried through at what it actually cost rather
  than at list price, and the `net_` columns use the net effective figures, net of any declared
  EDP or private-pricing [`discount`](scenarios.md#discount) as well. Credit, refund and tax rows
  never enter a host's cost basis. FOCUS splits the same hosts by the same shares, but replaces the
  host's charge instead of adding rows, and reports unused capacity as one row of its own. It leaves
  the same things unsplit: host hours with no workload, Fargate tasks, unused commitment, commitment
  purchases, credits, refunds and tax. See
  [Split cost allocation charges](OUTPUT_FORMAT_SPEC.md#split-cost-allocation-charges).

- **Commitment dates on CUR rows show the full term.** A commitment ended early (by
  `expire_commitment` or `duration_hours`) stops covering usage at that point, but
  `reservation_end_time` / `savings_plan_end_time` and the upfront `Fee` row's interval still run to
  the start plus the term. A convertible reservation given up in an exchange is the exception: from
  the period of the exchange on, it ends there.
- **Restated bill delivery is a deterministic calendar replay.** With
  `output.cur.restated_bill` (or `--restated-bill`) CUR 2.0 writes dated executions of each billing
  period in the create-new delivery layout, but it is not driven by real AWS delivery events: the
  snapshot cadence is a fixed `snapshot_interval_hours` schedule clamped to simulation start (so
  nothing is delivered before usage exists) rather than variable AWS execution timing, late arrival
  is a flat per-product-code hour lag with no per-row randomness, period-tail
  rows (credits, refunds, tax and the support plan fee with its discount row) appear only at the
  close snapshot, and the final snapshot is always the normal full output. It is opt-in, FOCUS
  output and ground truth are unchanged, and default-off output is unchanged; when enabled there
  is no bare data file at the default `cur2/data/BILLING_PERIOD=.../` path, only the execution
  folders and the top-level latest-pointer manifest.
- **AWS Marketplace subscriptions are flat fees.** A scenario can declare hourly or monthly
  Marketplace subscriptions, billed under `bill_billing_entity = "AWS Marketplace"` with the
  seller as legal entity and never covered by a commitment. Each one is a single fixed fee:
  usage-metered dimensions, annual or multi-year contracts, proration, private offers, free trials
  and Marketplace AMI software charges tied to an EC2 instance are not modelled. Their default usage
  types and product codes are CURGen's own spellings. CUR 2.0 bills a monthly `Fee` row as a
  `Purchase` spanning the charge start to the next calendar month start, with blank rates and
  product detail and its own per-seller invoice; hourly usage keeps its hourly row and
  per-seller Marketplace invoice. See
  [AWS Marketplace line items](OUTPUT_FORMAT_SPEC.md#aws-marketplace-line-items).
- **Credits, refunds and tax are declared, not generated.** A scenario lists them under
  `credits:`, `refunds:` and `tax:`, and they render as `Credit`, `Refund` and `Tax` line items
  (FOCUS `Credit`, `Adjustment`, `Tax`). The amounts are computed from the run's own charges, but
  CURGen does not decide *when* AWS would grant a credit or levy a tax: there are no promotional
  credits, no service-credit lifecycle and no tax jurisdiction rules. A credit is a USD balance
  applied to eligible AWS usage and recurring fees, refunds are one-off, and tax is a flat rate on
  a net base per account, product code and billing entity. With a
  [`discount`](scenarios.md#discount) declared, that eligible amount and that tax base are the
  charge after the discount, though a discount on an upfront fee never lowers the credit-eligible
  amount. Tax and refund rows span the whole calendar billing period in CUR 2.0 and FOCUS. In
  CUR 2.0, credit and refund rows bill usage amount `0`, tax rows carry no rates or flat product
  detail, and no adjustment row carries a resource ID. See [Credits, refunds and tax](OUTPUT_FORMAT_SPEC.md#credit-refund-and-tax-line-items).
- **Amazon Bedrock prompt caching uses one cache price per model.** Each model, tier and region carries at most one cache-read and one cache-write rate in the snapshot, so a separate 1-hour cache price is not modelled; cache writes use the snapshot's cache-write rate. Cache tokens with no published price for that model, tier and region are not billed: the row is omitted and the run reports a pricing fallback (which `--strict` rejects) instead of dropping them silently. `hourly_input_tokens` means tokens neither read from nor written to the prompt cache (AWS's `inputTokens`), so uncached input, cache reads and cache writes never count the same token twice.
- **Athena covers SQL queries and capacity reservations.** A workgroup declares the data its queries
  scan, so CURGen models neither single queries nor AWS's 10 MB minimum for each one. Reservations
  bill whole hours from the first hour boundary after creation, where AWS bills by the minute.
  Queries on a reservation are not linked to it, and AWS's account quota on DPUs is not enforced.
  Athena for Apache Spark and the DuckDB engine are not modelled. Federated queries, and the S3
  requests and Glue Data Catalog calls that real queries make, are not derived from a workgroup.
- **Glue covers Spark ETL jobs, crawlers and the Data Catalog.** Runs start on the hour, on a fixed
  daily schedule, and always take their declared length. Rates are for Glue 5.1 and earlier; the
  lower Glue 6.0 rates are not modelled. AWS bills at least one minute and 2 DPUs for a Spark job and
  10 minutes for a crawler run, and CURGen rejects anything smaller instead of rounding it up. The
  Data Catalog is billed from the first object and request, because free tiers are never subtracted.
  Ray and Python shell jobs, interactive sessions, development endpoints, DataBrew, zero-ETL,
  Data Quality, and table optimization and statistics are not modelled.
- **AWS Support fees are opt-in and monthly.** A scenario can declare a `support:` plan (see
  [Scenarios](scenarios.md#support)); CUR 2.0 then gains one plan-fee `Usage` row per billing
  period. The fee is the greater of the plan minimum or the tiered percentage of the period's gross
  AWS charges, is not prorated for a partial month, excludes Marketplace unless
  `include_marketplace` opts in, and is outside the credit/refund/tax bases. The CUR 2.0 row
  spans the whole calendar month ending 23:59:59 on its last day with blank operation columns.
  FOCUS renders it as one `Usage` row over the same period (gross in `ListCost`, net of a discount
  in `BilledCost`). Its unit there is `Months`, where CUR 2.0 has `Dollar`: AWS does not publish the
  unit its FOCUS export uses, so this is an assumption. Hourly ground-truth checkpoints exclude the
  fee; the `support_charge` record is the answer key.
- **`line_item_line_item_type` is `Usage` for on-demand and Spot usage, plus the commitment and
  adjustment line-item types.** That covers `Fee`, `RIFee`, `DiscountedUsage`, the
  `SavingsPlan*` rows, and `Credit`, `Refund` and `Tax` when declared.
- **Volume tiers cover API Gateway, CloudFront data transfer, S3 data transfer out, S3 storage,
  interface endpoint data processing and CloudWatch custom metrics.** The storage tiers are those of
  `STANDARD` and of Intelligent-Tiering's Frequent Access. Usage is
  counted across all accounts in the run, per region or edge geography, from the start of the
  month or of the run, whichever is later: CURGen does not know what was used before the run
  began. Usage is counted before any free tier, which is not modelled. Other meters AWS prices by
  volume are billed at their first tier, including Lambda duration, SQS, SNS,
  CloudWatch Logs and Bedrock. S3 is the only source of internet data transfer, so AWS's sharing
  of that tier with EC2 and other services does not arise.
- **An S3 bucket keeps all its data in one storage class**, and bills what the scenario declares:
  - **Minimum storage duration.** The bill charges for the rest of it when data is deleted, shrunk
    or moved to another class too soon. CURGen records when data arrived in a class, and removes the
    oldest first. Data in a `baseline` bucket is past the minimum when the run starts. The daily rise and fall of the [`demand`](scenarios.md#demand) curve
    counts as new data only when a bucket holds more than it has before, and never as a deletion.
    Data that is overwritten in place is not modelled.
  - **Intelligent-Tiering shares are declared, not simulated.** Data does not move between access
    tiers by itself, and every declared object is charged for monitoring, although AWS does not
    monitor objects under 128 KB.
  - **Lifecycle transitions are events, not rules.** `transition_s3_buckets` moves every object in
    the bucket at once, in the directions AWS allows. Size limits, the 40 KB of index data AWS adds
    to each `GLACIER` object, and restore requests are not modelled.
  - **`object_count` is fixed** until an event changes it. It does not follow `storage_gb`.
  - **`DEEP_ARCHIVE` has no retrieval or early-deletion charge**, because CURGen has no price for
    them. Asking for retrieval from it is an error. Expedited retrieval is not available.
- **CloudWatch metrics are billed as groups, and some row details are assumptions.** A
  `create_cloudwatch_metrics` resource is a number of custom metrics in one namespace, with the
  requests made for them. AWS [bills them to an account and
  region](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_billing.html),
  so their rows have no resource ID. They have no tags either, because
  [only some CloudWatch resources can be tagged](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Tagging.html).
  AWS does not document the following, so they are CURGen's reading:
  - each group has its own row, where AWS may add up an account's usage of a type in one row an hour;
  - custom metric rows have the operation `MetricStorage`, API request rows `PutMetricData` and
    alarm rows `Unknown`, where AWS's price list leaves the operation blank;
  - dashboard rows name no region and have `product_location` `Any`, as the price list does. A
    dashboard with up to 50 metrics bills `DashboardsUsageHour-Basic`, and a larger one
    `DashboardsUsageHour`, at the same price.

  A month is 730 hours: a metric, alarm or dashboard bills 1/730 of its monthly price for each hour
  it exists. Counts and request volumes stay as declared and do not follow the demand curve.
  **Not modelled:** the free tier, requests other than PutMetricData and GetMetricData, metric
  streams, Metrics Insights and anomaly detection alarms, Contributor Insights, Container
  Insights, Logs Insights, Synthetics and RUM.
- **Usage types are region-prefixed.** Outside us-east-1, `line_item_usage_type` carries the
  AWS region code (`USW2-BoxUsage:...`, `EU-Requests-Tier1`, `APS1-NatGateway-Hours`);
  us-east-1 is unprefixed except API Gateway, Athena, Glue, Secrets Manager, EKS, Fargate, SageMaker
  and Amazon VPC (`USE1-`) and KMS
  (the full region name, `us-east-1-KMS-Keys`). CloudFront carries an edge-geography prefix
  instead (`US-DataTransfer-Out-Bytes`, `EU-Requests-Tier2-HTTPS`), and its rows
  [name that geography](OUTPUT_FORMAT_SPEC.md#cloudfront-edge-geographies), not a region. Each distribution bills all
  its traffic to the one geography its region maps to; a mix of viewer geographies is not modelled.
- **Some columns are out of scope, not merely null.** They are listed with the reason for each
  under [Out-of-scope columns](#out-of-scope-columns). Others are in scope but filled only when
  something on the bill needs them: the `split_line_item_*` columns on opt-in split cost rows,
  the `product_from_*` / `product_to_*` columns on
  [data transfer rows](OUTPUT_FORMAT_SPEC.md#data-transfer-endpoints), `cost_category` when a
  scenario declares [`cost_categories`](scenarios.md#cost_categories), and
  `line_item_iam_principal` when a Bedrock endpoint names its caller.
- **Cost categories follow AWS's rules, minus three features.** Conditions on the service use the
  CUR's product code (`service_code`), not Cost Explorer's service name, which no CUR column
  carries. Conditions on Bedrock product attributes, and split charge rules, are not modelled. When two category names normalize to the same
  `cost_category` key, AWS keeps one value without saying which; CURGen keeps the first declared.
  FOCUS output does not carry cost categories.
- **A Bedrock endpoint has one caller at a time.** `iam_principal` names the single IAM principal
  behind an endpoint's tokens, and an update can change it. A real endpoint can serve many callers
  in one hour, each on its own row; declare one endpoint per caller to model that. The tags AWS
  can attach to a principal (`iamPrincipal/...` in `tags`) are not modelled.
- **Tag maps use the CUR 2.0 key prefixes.** `resource_tags` keys are `user_`-prefixed and
  normalized (`CostCenter` is `user_cost_center`), and the combined `tags` column keeps the original
  key after `resourceTags/` (`resourceTags/CostCenter`). AWS describes the normalization in general
  terms, so CURGen applies the rules AWS lists for
  [Athena column names](https://docs.aws.amazon.com/cur/latest/userguide/cur-ate-run.html#column-transformations). Tag-based allocation queries should use those
  spellings. Underscore-prefixed simulator tags are omitted.
- **Tags can be realistically messy on the bill, but canonical tags never change.** With a
  scenario [`tagging_policy`](scenarios.md#tagging_policy), CUR 2.0 `resource_tags` / `tags`,
  FOCUS `Tags` and split-cost host tags show a deterministic projection of each resource's
  canonical tags; selectors and `modify_tags` still see canonical tags. Only the declared
  mechanisms are modelled — untagged share, missing required-key rate, key variants, value case
  variants, activation days and projection-only default tags. There is no random mid-life tag
  churn beyond activation dates, no free-form tag value mutation, and no AWS tag-policy or
  normalization engine; protected keys (underscore-prefixed internal keys, `ecs-cluster` and
  `Name`) are never altered or dropped. `ground_truth/tag_truth.json` is a per-resource snapshot
  of final canonical tags, not a time series: scripts that modify tags mid-run mean
  `canonical_tags` reflects each resource's final tags, while `projected` describes the
  steady-state projection and bill rows are time-gated by `activation`.
- **SKUs and rate IDs are synthetic identifiers in AWS's shape.** `product_sku` is a stable
  16-character identifier of the fields AWS documents (a SKU is `ProductCode + UsageType +
  Operation`). `pricing_rate_code` is `<product_sku>.<offer term code>.<rate code>` (16, 10 and 10
  characters of `[A-Z0-9]`, with `JRTCKXETXF` for `OnDemand` and a stable 10-character code derived
  from any other term); `pricing_rate_id` is a stable 12-digit number with no leading zero derived
  from the same inputs. `bill_invoice_id` is a stable 10-digit number with no leading zero derived
  from the seed and billing period, and FOCUS `InvoiceId` carries the same value.
  `product_instancesku` and `product_pricing_unit` are null on every row. The `product` map,
  `product_product_family`, `product_location` and `product_instance_family` follow the AWS price
  list where it publishes a value; unknown products, usage kinds and instance families get fewer
  map keys or blank columns rather than guessed values.
- **S3 resource IDs are bare bucket names**, as in AWS's data, while DynamoDB tables and load
  balancers are identified by their ARN.
- **Inter-region traffic is billed only when a scenario declares it, and only as EC2 transfer.**
  [`traffic.inter_region`](scenarios.md#inter-region-data-transfer) flows bill under `AmazonEC2`
  between zonal resources. Transfer that AWS bills under another product, such as S3 replication or
  DynamoDB global tables, and the separate VPC peering, Transit Gateway and Transfer Acceleration
  meters are not modelled. `line_item_operation` is empty on these rows, as it is in AWS's price
  list; a real bill may name an operation there. The `product_from_*` columns name the region being
  billed on both rows, which is how AWS's price list fills them, so on the inbound row they are the
  region the data arrives in. Ground truth's `from_region_code` is always the sending region.
- **Availability zones spread across the region; inter-AZ traffic is billed only when a scenario
  declares it.** Zonal products bill in a real zone of their region, chosen from the resource ID, so
  the placement is fixed by the seed and spreads resources across the region's zones; a scenario can
  pin one zone per baseline resource group or scripted launch. Regional and global products leave
  `line_item_availability_zone` null. Inter-AZ data transfer is modelled only for
  [`traffic.inter_az`](scenarios.md#inter-az-data-transfer) flows: a declared flow bills its
  GB/hour in both directions at the regional rate, while traffic no flow declares — between two
  resources, or within one zone — is still not inferred. A flow's groups are bound when it starts,
  so a resource created later never joins it. Zone names are the ones an account sees, not physical
  zone IDs: AWS maps each account's `us-east-1a` to a different physical zone, so two accounts' `a`
  zones are not the same hardware. The instance fields are populated only for products that have
  an instance type.
- **Line item descriptions are generated, not AWS's own text.** Every row's
  `line_item_line_item_description` follows AWS's wording (`$0.096 per On Demand Linux m5.large
  Instance Hour`), built from the row's rate, unit and product attributes. Tiered rates are not
  named by tier (AWS writes `first 10 TB / month`), and exact AWS phrasing differs for some
  services, so match descriptions by pattern, not by literal string.

### Out-of-scope columns

These CUR 2.0 columns are in the file with the right name and type, and null on every row.
`schemas/cur2_columns.json` marks them `in_scope: false`, and the
[schema reference](reference/schema.md) describes each one.

| Column | Why it is not filled |
|---|---|
| `discount_bundled_discount` | CURGen models none of the service pairs AWS bundles, such as Shield Advanced with WAF |
| `line_item_user_identifier` | AWS fills it for per-user subscriptions assigned through IAM Identity Center; CURGen bills none |
| `product_comment` | AWS's price list has no comment on any meter CURGen bills |
| `product_instancesku`, `product_pricing_unit` | Left blank by design; the unit is in `pricing_unit` |

## Pricing

- **Prices are a dated snapshot, not a live price list.** They come from the AWS Price List and go
  out of date as AWS changes prices. The [pricing reference](reference/pricing.md) shows the
  effective date, every price, and region coverage. A new snapshot replaces the old one through
  `make import-pricing`, which validates it first.
- **EC2 on-demand prices are per operating system and tenancy when the snapshot carries them.**
  `hourly_price` is the Linux/Shared rate; another operating system or tenancy costs that rate
  plus a per-instance-type premium from the snapshot's top-level `platform_premiums`. A premium
  the snapshot does not carry falls back to the Linux/Shared rate and is recorded as a pricing
  fallback. Dedicated Host tenancy is not priced per host.
- **A few prices have no published source.** Examples are S3 Deep Archive storage, ECS Fargate
  Spot, SNS FIFO in GovCloud and some SQL Server EE classes. They are listed in the snapshot's
  `provenance.omitted`, fall back to documented defaults, and are recorded in the run manifest.
  With `--strict`, a fallback gives a non-zero exit.
- **Extended support is explicit, not inferred.** Every price is a snapshot, so CURGen does not
  know when an engine version reaches its end-of-standard-support date. A scenario must turn
  extended support on with the `extended_support` event field (and RDS
  `extended_support_tier`); otherwise the instance or cluster keeps billing at the standard rate.
  Only the mysql and postgres engines offer RDS Extended Support; the model rejects the flag on
  any other engine. The charge stops while an RDS instance is stopped, because AWS ends it "when
  you shut down or delete an instance" ([RDS pricing](https://aws.amazon.com/rds/mysql/pricing/)).
- **A baseline RDS instance with `state: stopped` starts its seven-day restart clock at
  simulation start.** AWS restarts any DB instance left stopped for seven continuous days, which
  CURGen models for both scripted stops and baseline stopped instances: after seven continuous
  days the instance restarts automatically and bills instance hours again. For a baseline entry
  the scenario does not say when it was stopped, so the seven days count from simulation start
  rather than from the backdated `age_days` creation date.
- **Aurora usage is what the scenario declares.** CURGen does not grow the cluster volume, derive
  I/O from traffic or work out the
  [free backup allowance](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-storage-backup.html):
  `backup_storage_gb` is the billed amount, and a Serverless v2 instance bills one average
  capacity rather than a scaling curve. Demand variation leaves all of it flat. **Not modelled:**
  Backtrack, Global Database, Aurora Extended Support, Aurora DSQL, failover, snapshot export, and
  the restart AWS needs to switch the storage configuration of NVMe-based instance classes.
- **Aurora prices do not say which engine sells an instance class.** A class that only one of
  Aurora MySQL and Aurora PostgreSQL offers is priced for the other too. A class or storage
  configuration with no price in a region is never priced from the other configuration: it bills
  zero and is recorded as a pricing fallback.
- **AWS lists Aurora PostgreSQL's Standard storage and I/O under two operations.** CURGen's
  Aurora operations are the ones in AWS's price list: the plain `CreateDBInstance` for Standard
  storage and I/O, and the engine's code for every other Aurora row. The price list also has Standard
  storage and I/O under Aurora PostgreSQL's own `CreateDBInstance:0021`, at the same price, so
  AWS may use either. CURGen always writes the plain form.
- **Aurora's other CUR conventions follow AWS's documentation.** An I/O-Optimized instance's normalization factor is 1.3 times its size's, following
  AWS's [table of normalized units](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/USER_WorkingWithReservedDBInstances.html).
  Cluster rows have no Availability Zone, because the volume spans three.
- **Aurora is never covered by a commitment.** AWS sells Aurora reserved DB instances, but CURGen
  has no rates for them, so a reservation with an Aurora engine is rejected when the scenario
  loads. Reservations for other RDS engines never match Aurora usage. Compute and EC2 Instance
  Savings Plans do not cover RDS, and Database Savings Plans are not modelled.
- **Commitment rates come from a separate dated pricing artifact (`pricing/commitments/`),
  with optional per-scenario `discount_rate` / `effective_rate` overrides.** The bundled
  files carry public AWS list rates for EC2, RDS, ElastiCache, OpenSearch and Redshift RIs plus
  EC2, ECS Fargate and Lambda Savings Plans, loaded lazily only when a scenario declares
  commitments and refreshed through `make import-commitments-pricing`.

## Correctness and reproducibility

- **A run that silently degraded still exits `0`** unless you pass `--strict`. A scripted event
  whose selector matched nothing or silently did nothing, an action that refused a selected
  resource, a declared field that its action or service never reads, and a price that fell back
  to a default are reported on stderr and recorded under `diagnostics` in `manifest.json`, but
  don't fail the run. Use `--strict` in CI.
- **`manifest.json` has no expected costs, by design.** `expected_cost_changes[]` lists each
  scripted event's `hour` and `action`, plus a pointer to where the delta lives. The per-event
  delta can't be computed exactly at that point: `launch_instances` returns while instances are
  still pending, so its cost lands later. The authoritative deltas are in `ground_truth/*.jsonl`.
- **Byte-identical output holds within an environment, not across pyarrow versions.** pyarrow
  writes its own version into the Parquet footer, so the same simulation under two pyarrow versions
  gives identical rows but slightly different bytes.

## Output

- **`--fidelity aggregated` mixes daily and hourly rows in one file.** AWS exports use one
  granularity. Use `--fidelity full` for hourly throughout or `--cur-granularity daily` to roll
  every row up to its UTC day. See
  [Daily aggregation](OUTPUT_FORMAT_SPEC.md#daily-aggregation) and
  [Uniform daily output](OUTPUT_FORMAT_SPEC.md#uniform-daily-output).
- **FOCUS is opt-in and hourly by default.** It has its own `--focus-granularity daily`
  (`output.focus_granularity`) and never follows `--fidelity aggregated`; the two are independent.
  Daily rolls each one-hour charge period up to its UTC day and leaves one-off or longer rows
  alone. Three spec versions are
  supported, 1.2 (60 columns: 57 populated, 3 null), 1.4 (65 columns: 60 populated, 5 null) and
  1.5 (69 columns: 61 populated, 8 null),
  with 1.5 the default; `--focus-version` selects others and is repeatable. The columns for
  features CURGen does not model (capacity reservations, contracts, corrections) are present but
  null, and the `Allocated*` columns are filled only when split cost allocation is on. Declared credits,
  refunds and tax are emitted after each period's other rows as `Credit`, `Adjustment` (refund)
  and `Tax` charge categories. Service
  names follow the AWS product code, so EBS, NAT Gateway and EKS node-group rows are all
  `Amazon Elastic Compute Cloud`, as in AWS's own FOCUS export. A declared discount shows up as
  reduced `BilledCost`/`ContractedCost`/`EffectiveCost` on the charge itself. See
  [Known gaps](OUTPUT_FORMAT_SPEC.md#known-gaps).
- **FOCUS 1.2 follows AWS's published table, not a captured export.** Its columns, order and types
  are those AWS documents for `FOCUS_1_2_AWS`. AWS does not document every value, so some are
  assumptions, listed under [FOCUS 1.2](OUTPUT_FORMAT_SPEC.md#focus-12-the-aws-export-table). It
  has no split cost allocation rows, and AWS's `MONTHLY` granularity is not offered.
- **There is no CSV output.** CUR 2.0 is Parquet only. CloudTrail and inventory outputs were
  removed to keep CURGen focused on billing data. The tag `pre-cloudtrail-inventory-removal` marks
  the last commit that had them.
