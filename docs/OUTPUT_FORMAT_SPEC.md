# CURGen Output Format Specification

**Version:** 3.64
**Status:** Stable
**Audience:** Consumers of CURGen output (mock AWS API servers, cost-analysis/FinOps tooling, etc.)

This document defines the contract for CURGen's output directory structure and file formats. Any tool that consumes CURGen output should implement against this spec.

## Changelog

| Version | Date | Changes |
|---------|------|---------|
| 3.64 | 2027-01-01 | **Output format change.** CloudFront rows name their edge geography instead of the AWS Region of the distribution's account. In CUR 2.0, `product_region_code` is null and the `product` map has no `region`. Request rows have the geography in `product_location` with `product_location_type` `AWS Edge Location`; data transfer rows leave both null and have `transfer_type` `CloudFront Outbound`. In FOCUS, `RegionName` is the geography, and `RegionId` and `x_Region` in `SkuPriceDetails` are the one region code AWS uses for it, so `SkuPriceId` changes where that differs from the account's region. Costs, row counts, other services and ground truth are unchanged. See [CloudFront edge geographies](#cloudfront-edge-geographies). |
| 3.63 | 2027-01-01 | **Output format change.** FOCUS 1.2 writes the AWS usage type in `SkuMeter`, the value CUR 2.0 has in `line_item_usage_type`, instead of a generic label. FOCUS 1.4 and 1.5, costs, CUR 2.0 and ground truth are unchanged. See [FOCUS 1.2: the AWS export table](#focus-12-the-aws-export-table). |
| 3.62 | 2026-12-31 | CloudWatch custom metrics, alarms, dashboards and API requests are simulated, under `AmazonCloudWatch` beside CloudWatch Logs. Custom metrics are billed at AWS's [monthly volume tiers](#monthly-volume-tiers). Metric and API request rows leave `line_item_resource_id` and `resource_tags` blank in CUR 2.0, and `ResourceId`, `ResourceName`, `ResourceType` and `Tags` in FOCUS. Dashboard rows have no region. Ground truth records which metric group a charge came from. Scenarios without the new actions are unchanged. |
| 3.61 | 2026-12-31 | EBS snapshots are simulated. CUR 2.0 and FOCUS add `AmazonEC2` rows with the usage types `EBS:SnapshotUsage`, `EBS:SnapshotArchiveStorage`, `EBS:SnapshotArchiveRetrieval` and `EBS:SnapshotArchiveEarlyDelete`, and the snapshot's ARN as the resource ID. Ground truth adds the resource type `ebs_snapshot` with its own fields. A run without snapshots is unchanged. See [EBS snapshots](#ebs-snapshots). |
| 3.60 | 2026-12-31 | Aurora MySQL and Aurora PostgreSQL clusters are simulated. CUR 2.0 and FOCUS add `AmazonRDS` rows for instance hours (`InstanceUsage`, `InstanceUsageIOOptimized`), Serverless v2 capacity, cluster storage, I/O requests and backup storage. Ground truth adds the resource types `aurora_cluster` and `aurora_instance`. A run without Aurora is unchanged. |
| 3.59 | 2026-12-31 | Amazon VPC is simulated. CUR 2.0 and FOCUS add `AmazonVPC` rows for public IPv4 addresses (`PublicIPv4:InUseAddress`, `PublicIPv4:IdleAddress`), interface endpoints (`VpcEndpoint-Hours`, `VpcEndpoint-Bytes`) and Transit Gateway VPC attachments (`TransitGateway-Hours`, `TransitGateway-Bytes`). Interface endpoint data is billed at [monthly volume tiers](#monthly-volume-tiers). Ground truth adds the resource types `public_ipv4`, `vpc_endpoint`, `transit_gateway` and `transit_gateway_attachment` with their [service-specific fields](#service-specific-fields). A run that declares none of them is unchanged. |
| 3.58 | 2026-12-31 | AWS Glue is simulated. CUR 2.0 and FOCUS add `AWSGlue` rows for Spark jobs (`ETL-DPU-Hour`, `ETL-Flex-DPU-Hour`), crawlers (`Crawler-DPU-Hour`) and the Data Catalog (`Catalog-Storage`, `Catalog-Request`). Ground truth adds the resource types `glue_job`, `glue_crawler` and `glue_catalog`, and the `schedule` cause. A run without Glue is unchanged. |
| 3.57 | 2026-12-31 | Amazon Athena is simulated. CUR 2.0 and FOCUS add `AmazonAthena` rows for data scanned (`DataScannedInTB`) and reserved capacity (`ReservedCapacityInDPUHours`), and ground truth adds the resource types `athena_workgroup` and `athena_capacity_reservation`. A run without Athena is unchanged. |
| 3.56 | 2026-12-31 | Amazon SageMaker is simulated. CUR 2.0 and FOCUS add `AmazonSageMaker` rows for the instance hours of endpoints, notebook instances, and training, processing and batch transform jobs. Ground truth adds the resource types `sagemaker_endpoint`, `sagemaker_notebook` and `sagemaker_job`. A run without SageMaker is unchanged. |
| 3.55 | 2026-12-31 | S3 bills more than a flat price per stored GB. Storage in `STANDARD` and in Intelligent-Tiering's Frequent Access tier is billed at AWS's [monthly volume tiers](#monthly-volume-tiers), so runs that store more than the first tier cost less and have `usage_tier` records. Scenarios can add retrieval, early deletion, Intelligent-Tiering access tiers and monitoring, and lifecycle transitions, each under AWS's own [usage types](#s3-usage-types). `product_fee_code` and `product_fee_description` are now `in_scope` and filled on S3 fee rows. Ground truth adds the `one_time_charge` record type, `one_time_cost` on the checkpoint of an hour that has one, and `observed.one_time_cost` in `anomalies.json`. An S3 bucket's `usage_tiers` list now includes its storage meter. Runs without large buckets or the new settings have the same rows and costs. |
| 3.54 | 2026-12-30 | **Output format change.** FOCUS 1.2 writes a Savings Plan's charges as AWS's export does. `ServiceName` is `Savings Plans for AWS Compute usage`. The hourly fee and unused commitment are priced in `Hours`, with the fee or unused amount in `ListCost`, `ContractedCost` and their unit prices instead of `0`, and the fee has `CommitmentDiscountStatus` `Used`. `SUM(ListCost)` in the 1.2 file therefore exceeds CUR 2.0's public On-Demand total by those amounts. Billed and effective costs, FOCUS 1.4 and 1.5, CUR 2.0 and ground truth are unchanged. See [FOCUS 1.2: the AWS export table](#focus-12-the-aws-export-table). |
| 3.53 | 2026-12-29 | **Output format change.** DynamoDB tables with `table_class: STANDARD_IA` bill AWS's Standard-IA usage types (`IA-ReadCapacityUnit-Hrs`, `IA-WriteCapacityUnit-Hrs`, `IA-ReadRequestUnits`, `IA-WriteRequestUnits`, `IA-TimedStorage-ByteHrs`) at their own rates in CUR 2.0, FOCUS and ground truth, instead of the Standard ones. Their `product` attributes, SKU, rate identifiers and CUR 2.0 descriptions follow, and FOCUS `SkuPriceDetails` adds `x_TableClass`. Ground truth records of every DynamoDB table add `table_class`. Standard tables' CUR 2.0 and FOCUS rows are unchanged. |
| 3.52 | 2026-12-29 | EC2 On-Demand Capacity Reservations, convertible Reserved Instance exchanges and DynamoDB reserved capacity are simulated. CUR 2.0 populates `capacity_reservation_capacity_reservation_arn`, `_status` and `_type` and adds `Reservation:<type>` and `UnusedBox:<type>` usage; FOCUS populates `CapacityReservationId` and `CapacityReservationStatus`. DynamoDB reserved capacity bills as `HeavyUsage:dynamodb.read` / `HeavyUsage:dynamodb.write` with `pricing_purchase_option` `Heavy Utilization`. Ground truth adds the `commitment_exchange` record type, the `capacity_reservation` cause and resource type, and `capacity_reservation_arn` on EC2 records; `contract_truth.json` adds `exchanged_from`, `exchanged_for` and `true_up` to each commitment and three `dynamodb_*` fields to each period's `reserved_instances`. A run that declares none of them writes the same CUR 2.0, FOCUS and JSONL rows as before. |
| 3.51 | 2026-12-29 | CUR 2.0 fills columns that were blank. Internet data transfer rows (S3 `DataTransfer-Out-Bytes` and CloudFront `<geography>-DataTransfer-Out-Bytes`, with their discount rows) carry `product_from_location`, `product_from_location_type`, `product_to_location` and `product_to_location_type`, and S3's also carry `product_from_region_code`. A scenario's [`cost_categories`](scenarios.md#cost_categories) fill `cost_category` and add `costCategory/<name>` entries to `tags` on every line item. A Bedrock endpoint's `iam_principal` fills `line_item_iam_principal` and appears on its ground truth `state_change` records. `cost_category` and `line_item_iam_principal` are now `in_scope`. Without the two new scenario inputs, both stay as they were: an empty map and null. Costs, FOCUS and every other column are unchanged. See [Cost categories](#cost-categories) and [Bedrock callers](#bedrock-callers). |
| 3.50 | 2026-12-29 | **Output format change.** The CUR 2.0 `SavingsPlanUpfrontFee` description uses the wording on AWS's Savings Plans page and ends with an eight-digit plan ID: `USD $43.80 one-time fee for 1 year All Upfront Compute Savings Plans ID: 70352035`, or `... for 3-year Partial Upfront us-east-2 T3 Instance Type EC2 Savings Plans ID: 12355516` for an EC2 Instance plan. No other column, cost, row count or file changes. See [Savings Plan fee shape](#commitment-line-items). |
| 3.49 | 2026-12-29 | **Output format change.** FOCUS fee, tax and adjustment rows have the same region and charge period as their CUR 2.0 rows. A Savings Plan's recurring fee and unused commitment have `RegionId` `global` and `RegionName` `Any`, for Compute and EC2 Instance plans alike. A monthly Marketplace fee has no region, and its `SkuPriceId` no longer depends on one. Tax, refund and AWS Support rows span the whole calendar billing period, a monthly Marketplace fee runs from the charge to the start of the next month, and an upfront reservation fee covers its whole term. `ChargeDescription` leaves the region out when a charge has none, instead of saying `Unknown Region`. Costs, row counts, CUR 2.0 and ground truth are unchanged. |
| 3.48 | 2026-12-28 | **Output format change.** CUR 2.0 writes AWS's Reserved Instance and Savings Plan conventions. `SavingsPlanNegation` is aggregated (one row per hour, account, plan, SKU, Availability Zone and rate, with no resource ID or tags) instead of one row per covered resource. The upfront reservation `Fee` is a `Purchase` with its own invoice, spans the whole term and carries the reservation count and term hours, with blank rates and pricing strings; `RIFee` ends at 23:59:59 and is marked `Original`. Commitment start and end times carry milliseconds and end one second before the term does; `DiscountedUsage` leaves them blank and gets AWS's description. Savings Plan usage rows leave the `pricing_*` purchase columns blank, Compute plans report `savings_plan_region` `Any`, `SavingsPlanRecurringFee` carries AWS's global product columns, and `reservation_subscription_id` is blank outside reservation rows. RDS reservation ARNs are `arn:aws:rds:<region>:<account>:ri:<id>` and OpenSearch's use `es`, in CUR 2.0, FOCUS and ground truth; FOCUS `InvoiceId` follows the new purchase invoice. Costs per billing period, account and line item type are unchanged. See [Commitment line items](#commitment-line-items). |
| 3.47 | 2026-12-28 | **Output format change.** CUR 2.0 writes AWS's adjustment, Support, Marketplace-fee and invoice conventions, and the split cost net columns follow the other net columns. Tax and refund rows span the whole calendar billing period; credit and refund rows bill usage amount 0 and `pricing_term` `OnDemand`; tax rows leave rates, pricing strings and flat product columns blank, keep only `product_name` in the `product` map, and describe themselves as `Tax for product code <line_item_product_code>`; credits and refunds leave rate identifiers blank and no adjustment row carries a resource ID. The Support `Usage` row spans the whole calendar month ending 23:59:59 on its last day with blank operation columns, and its discount row shares the interval. Marketplace monthly `Fee` rows bill as `Purchase`, usage amount 0, unit `Months`, blank rates and rate code, `pricing_public_on_demand_cost` 0, blank region/location/servicecode/usagetype/family product columns, and an interval from the charge to the next calendar month start; hourly Marketplace usage is unchanged. Invoices are per billing period, bill type, billing entity and seller, used for refunds, Marketplace usage, Marketplace fees and Marketplace tax in CUR 2.0 and FOCUS while the plain monthly AWS invoice keeps its ID and `InvoiceDetailId` stays unique. `split_line_item_net_split_cost` and `split_line_item_net_unused_cost` are null unless a `discount` is declared. Costs and totals, FOCUS rows (apart from invoice IDs), ground truth and row counts are unchanged. |
| 3.46 | 2026-12-28 | **Output format change.** CUR 2.0 follows AWS's column conventions: columns are in alphabetical order and `product_instanceSKU` is renamed `product_instancesku`; timestamps are Parquet `INT64` microsecond timestamps with no timezone annotation, holding the UTC wall-clock value; 36 columns are non-nullable (`nullable: false` in `schemas/cur2_columns.json`) with `0.0` for an inapplicable number and `""` for the five non-nullable reservation strings; every other string column writes blank as null; every map column is never null and writes an empty map when empty; `product_instancesku` and `product_pricing_unit` are null on every row and out of scope; every `line_item_net_*`, `reservation_net_*` and `savings_plan_net_*` column is null unless the scenario declares a `discount` (with a discount they behave as before); `pricing_rate_code` is `<product_sku>.<offer term code>.<rate code>` (16.10.10 characters of `[A-Z0-9]`, `JRTCKXETXF` for OnDemand) and `pricing_rate_id` is a 12-digit number with no leading zero; `bill_invoice_id` is a 10-digit number with no leading zero derived from the seed and billing period (FOCUS uses the same invoice ID); `bill_invoicing_entity` is `Amazon Web Services, Inc.` on every row; and `curgen-cur2-Manifest.json` has exactly `executionId` (UUID), `exportArn`, `columns` (`string`/`double`/`timestamp`/`map`), `dataFiles` (full `s3://curgen-example-bucket/curgen-cur2/...` URIs), `additionalOutputFiles` and `additionalInfo` (`{"rowCount": n}`), with no `billingPeriod` key. Restated-bill manifests use the same keys plus `snapshotTime`, `final` and `invoiced`, with execution-folder data URIs. Costs, row counts and ground truth are unchanged. |
| 3.45 | 2026-12-28 | **Output format change.** `pricing_term` is `OnDemand`, `Reserved` or `Spot`; `On-Demand` and `SavingsPlan` are no longer written. Savings Plan covered usage and its negation are `OnDemand`, and the plan's fee rows are `Reserved`. EC2 Spot rows are `Spot` and leave `line_item_unblended_rate`, `line_item_blended_rate` and `line_item_net_unblended_rate` null; their costs are unchanged. The `product` map gains `marketoption` (`OnDemand` or `Spot`) on EC2 instance usage and `equivalentondemandsku` on Spot rows. DynamoDB tables and load balancers use their ARN as the resource ID in CUR 2.0, FOCUS and ground truth, which also changes those rows' `identity_line_item_id`. Demand variation is seeded by the resource ID, so load balancer capacity units and DynamoDB usage shift slightly in runs that use it; every other usage charge is unchanged. |
| 3.44 | 2026-12-28 | **Output format change.** FOCUS data files name the codec actually written, as CUR 2.0 files do: `curgen-focus-v1_5.<codec>.parquet`, so a default run writes `curgen-focus-v1_5.zstd.parquet` instead of `curgen-focus-v1_5.parquet`. The codec is selected by the new `output.focus.compression`; `zstd` at level 7 remains the default, so file contents are unchanged. `manifest.json` records `output.focus.compression` when the run writes FOCUS. FOCUS manifest names, CUR 2.0 and ground truth are unchanged. |
| 3.43 | 2026-12-27 | FOCUS output adds spec version 1.2, written as AWS Data Exports' `FOCUS_1_2_AWS` table: 60 columns, including `x_Discounts`, `x_Operation` and `x_ServiceCode`, with double costs and quantities, map-typed `Tags` and `SkuPriceDetails`, and unsplit host charges. Select it with `--focus-version 1.2` / `output.focus_versions`. The default stays 1.5, and the 1.4 and 1.5 files, CUR 2.0 and ground truth are unchanged. See [FOCUS 1.2: the AWS export table](#focus-12-the-aws-export-table). |
| 3.42 | 2026-12-26 | **Output format change.** FOCUS renders the optional AWS Support plan fee as one `Usage` row per billing period (the CUR Support `Usage` row): `ChargeFrequency="Usage-Based"`, `PricingCategory="Standard"`, quantity `1` `Months`, `ListCost` at the gross plan fee and, when a discount is declared, `BilledCost`, `ContractedCost` and `EffectiveCost` net of it. `SUM(BilledCost)` and `SUM(ListCost)` therefore equal CUR 2.0's `SUM(line_item_unblended_cost)` and `SUM(pricing_public_on_demand_cost)` on support runs. The service identity is `Management and Governance` / `Support`, named after the plan's CUR product name. Runs without a `support:` block are unchanged, as are CUR 2.0 and ground truth. |
| 3.41 | 2026-12-26 | **Output format change.** FOCUS `ListUnitPrice`, `ListCost` and `PricingCurrencyListUnitPrice` on EC2 Spot rows are the public On-Demand price instead of the Spot rate, so `SUM(ListCost)` equals CUR 2.0's `SUM(pricing_public_on_demand_cost)` on Spot runs. Contracted, billed and effective figures, `SkuPriceId`, CUR 2.0 and ground truth are unchanged. |
| 3.40 | 2026-12-26 | **Output format change.** Savings Plan fee rows use AWS's usage-type and description spelling: `ComputeSP:1yrPartialUpfront` for a Compute plan and `USE2-EC2SP:t3.1yrPartialUpfront` for an EC2 Instance plan (term in `1yr`/`3yr`, payment option compacted; EC2 plans carry the regional prefix and family, Compute plans none), with descriptions such as `1 year Partial Upfront Compute Savings Plan` and `USD $43.80 one-time fee for ...`. `SavingsPlanRecurringFee` rows carry quantity `1` `Hrs` and rate = hourly recurring fee (quantity becomes the day's hours after a daily rollup, rate stays hourly); `SavingsPlanUpfrontFee` rows carry quantity `1` `Quantity` and rate = cost. `savings_plan_*` columns, costs, covered usage and FOCUS are unchanged; `identity_line_item_id` changes on these rows because usage type, rate and description are part of the hash. |
| 3.39 | 2026-12-26 | **Output format change.** `resource_tags` names are normalized the way AWS documents, so `user_CostCenter` becomes `user_cost_center`; the combined `tags` column keeps keys verbatim. The `product` map gains `gpu` on EC2 instance types for which AWS publishes a GPU count. |
| 3.38 | 2026-12-26 | **Output format change.** CUR 2.0 values use AWS's own spellings. RDS instance classes shorten `xlarge` to `xl` (except families m1, m2, m3, m4, r3, r4, t2, t4g, x2g and `db.x1e.xlarge`), OpenSearch usage types drop the trailing `.search`, Network and Gateway Load Balancers use `LCUUsage`, EKS and Fargate usage types carry `USE1-` in us-east-1, and each service uses AWS's operation codes (including `EKSPod-EC2` / `ECSTask-EC2` on split cost rows), units (`Keys`, `Secrets`, `API Requests`, `GB-Mo`, `Lambda-GB-Second`, `hours`, `Hours`) and `awskms` product code. `product_product_family`, `product_location`, `product_instance_family` and the `product` map follow the AWS price list; the map holds sorted snake_case attributes and never repeats a top-level `product_*` column. `identity_line_item_id` is a 52-character lowercase base32 SHA-256 of the charge identity, stable across hours and only unique together with `identity_time_interval`. `RIFee` rows carry the covered product's operation, an hourly rate, normalization and an AWS-style description; uncovered EC2 `BoxUsage` and RDS instance-hour rows carry normalization; S3 resource IDs are bucket names. Rates are unchanged; S3 storage quantities shift by under 1% in scenarios with demand variation. |
| 3.37 | 2026-12-25 | API Gateway requests, CloudFront data transfer and S3 data transfer out are billed at AWS's [monthly volume tiers](#monthly-volume-tiers), counted across every account in the run. Rows of one usage type change rate during a month, and the hour that crosses a tier has two rows per resource. CloudFront previously billed each distribution one blended rate. Ground truth adds `state_change` records with cause `usage_tier` and a `usage_tiers` list. S3 buckets can bill `DataTransfer-Out-Bytes`, and AWS managed KMS keys have no `KMS-Keys` row. FOCUS rows that tie on every sort column now keep a fixed order. Runs that never leave a first tier have the same costs. |
| 3.36 | 2026-12-24 | A scenario can delete a resource and create it again under the same fixed name, so one resource ID can now belong to several resources, one after the other. In ground truth, the first `state_change` record after a `terminated` one with the same ID starts the new resource's own chain, and `tag_truth.json` has one entry per resource, each with a `created_at` when they share an ID. Output of scenarios that do not reuse a name is unchanged. |
| 3.35 | 2026-12-24 | FOCUS carries split cost allocation when `output.split_cost_allocation` / `--split-cost-allocation` is on. Each EKS node group and ECS-on-EC2 host charge is replaced by one row per pod or task, plus one row for unused capacity, and `AllocatedMethodId`, `AllocatedMethodDetails`, `AllocatedResourceId`, `AllocatedResourceName`, `AllocatedTags` and (1.5) `AllocatedServiceName` are filled on those rows. `ResourceId` stays the host, and costs and quantities still sum to exactly the unsplit charge. Runs with the option off are unchanged, as are CUR 2.0 and ground truth. The `kubernetes` preset has the option on, so its FOCUS output has more rows. See [Split cost allocation charges](#split-cost-allocation-charges). |
| 3.34 | 2026-12-24 | Scenario-declared [inter-region transfer](scenarios.md#inter-region-data-transfer) adds `AmazonEC2` `<SRC>-<DST>-AWS-Out-Bytes` rows and free `<DST>-<SRC>-AWS-In-Bytes` rows, which fill the `product_from_*` / `product_to_*` columns and a `transferType` key in the `product` map. Their ground truth records carry `transfer_type`, `from_region_code`, `to_region_code` and `gb_per_hour`. Inter-AZ rows now fill `product_from_*` / `product_to_*` in runs with commitments too, where they were null. Other output is unchanged. |
| 3.33 | 2026-12-24 | Ground truth adds the `extended_support` record type: one per resource and billing period billed for RDS or EKS Extended Support, with the hours and list-price cost of the surcharge lines and a breakdown by usage type, instance class and Multi-AZ. Its timestamps are UTC with `Z`. Runs with no Extended Support charge are unchanged, as are CUR 2.0 and FOCUS. |
| 3.32 | 2026-12-24 | **Output format change.** Every timestamp in `manifest.json` and ground truth (all record types and `tag_truth.json` `activation`) is UTC with a trailing `Z`, for example `2024-01-15T12:00:00Z`. Values and date-only fields are unchanged, as are CUR 2.0 and FOCUS. A scenario time with an offset is converted to UTC at load, and a date field given an offset uses the UTC day instead of dropping the offset. See [Timestamp Formats](#timestamp-formats). |
| 3.31 | 2026-12-24 | EBS rows match the AWS Price List. gp3 throughput is billed in `GiBps-mo` (FOCUS `GiBps-Months`) instead of `MBps-Mo` (`MBps-Months`): usage is 1,024 times smaller and the rate 1,024 times larger, so costs are unchanged. The description still states the rate per MiBps-month, as AWS's does. EBS storage and IOPS descriptions use AWS's wording and region spelling for each volume type, for example `$0.005 per provisioned IOPS-month of gp3 - US East (N. Virginia)`. |
| 3.30 | 2026-12-24 | A ground truth `state_change` record's `previous_state` always equals the `new_state` of the same resource's preceding `state_change` record. Transitions that pass through `stopping`, `deleting` or `UPDATING` (such as an RDS stop or an EKS node group scale) previously reported the state before the intermediate one, usually `active`. Re-pricing records (`demand`, `spot_price`) written during such a transition repeat the intermediate state. Costs, deltas, CUR 2.0 and FOCUS are unchanged. |
| 3.29 | 2026-12-24 | Daily commitment rows written by `--fidelity aggregated` / `output.cur.aggregation_enabled` keep a summed column null when every hourly value behind it is null, instead of writing `0.0` (for example `reservation_effective_cost` on `SavingsPlanCoveredUsage`). Nullness now matches the hourly rows in the same file and `daily` granularity. Totals, and runs without aggregation or without commitments, are unchanged. |
| 3.28 | 2026-12-23 | FOCUS renders Amazon Bedrock token charges as FOCUS 1.5 AI model billing: `ConsumedUnit` stays `Tokens` with raw token counts, while `PricingUnit` is `1000000 Tokens` and `PricingQuantity` plus the four unit-price columns are per million tokens (the block rate is computed exactly in Decimal before ten-decimal rounding, and costs are unchanged). `SkuPriceDetails` gains `TokenDirection`, `TokenCacheAction`, `ModelDeveloper`, `ModelFamily`, `ModelId` and `ModelVersion`; FOCUS 1.4 strips them and keeps only `x_` keys, while both versions keep the existing `x_*` properties. Bedrock `ServiceSubcategory` is now `Generative AI`; Bedrock `SkuId`s for cache rows and all Bedrock `SkuPriceId`s change. Cache tokens without a published price are reported as pricing fallbacks rather than silently dropped, and `ai-app` adds a cached support-agent endpoint. CUR 2.0, ground truth, prices and schemas are unchanged. |
| 3.27 | 2026-12-23 | CUR 2.0 can use one time granularity throughout via `output.cur.granularity` / `--cur-granularity hourly\|daily` (default `hourly`). `daily` rolls every hourly row, including commitment-covered and split cost allocation rows, up to its UTC day in every billing period, and wins over `output.cur.aggregation_enabled` / `--fidelity aggregated` (`hourly_window_days` then has no effect). Hourly stays the default and keeps earlier output byte-for-byte, including the mixed `--fidelity aggregated` file. Split cost allocation rows roll up with their host rows in `daily` mode, with `split_line_item_split_usage_ratio` recomputed for the day; rows that are not hourly (`Fee`, `SavingsPlanUpfrontFee`, `RIFee`, credits, refunds, tax, support and monthly Marketplace fees) pass through unchanged. `manifest.json` records `output.cur.granularity` only when it is `daily`. |
| 3.26 | 2026-12-23 | Ground truth's `state_change` and `tag_change` records report the change's actual `cause` instead of always `scripted_event`: `stochastic_event` for events on the `stochastic_events` timeline and their delayed transitions, `automatic_restart` for the RDS seven-day automatic restart and its delayed completion, and `scripted_event` for scenario `scripted_events`, scenario-declared traffic flows or direct calls. Delayed transitions inherit the cause that started them. Existing `demand`/`spot_price` causes, commitment lifecycle, Marketplace and support causes, costs and deltas are unchanged. |
| 3.25 | 2026-12-22 | EC2 Spot instances are simulated, priced from a scenario-declared `spot:` block (no built-in default). CUR 2.0 renders `SpotUsage:<type>` (`Usage`) with the region prefix, an approximate `:SVnnn` operation suffix, the Spot rate in unblended cost/rate and the on-demand rate in `pricing_public_on_demand_cost`/`rate`; `pricing_term` stays `On-Demand`, `pricing_purchase_option` stays null and no product market option is added (AWS's published queries identify Spot by usage type). FOCUS renders Spot with `PricingCategory="Dynamic"` and all cost columns at the Spot rate. Ground truth's EC2 Spot `state_change`/`tag_change` records add `purchase_option: "spot"`, interrupted instances add `interrupted: true`, and a daily Spot re-pricing is a `state_change` with `cause: "spot_price"` that never counts as an anomaly effect. A run without Spot is byte-identical. |
| 3.24 | 2026-12-22 | Ground truth's `anomalies.json` gains an `observed` object on each anomaly recording what actually happened in the run: `status` (`fired`, `not_fired` or `unattributed`), event counts, `first_change_at`, the measured list-price `cost_delta_per_hour`, `ended_at`, and sorted `resource_ids`, `product_codes`, `services` and `account_ids`. The JSONL stream, CUR, FOCUS and `manifest.json` are unchanged. |
| 3.23 | 2026-12-22 | Ground truth gains `ground_truth/contract_truth.json` when the run has a contract feature (a discount, credits, refunds, tax, support, Marketplace subscriptions or any commitment). It records the resolved contract objects, every commitment's pricing, and one entry per billing period with the final CUR invoice totals (`billed_invoice` and `billed_by_line_item_type`) and period-level Savings Plan and Reserved Instance utilization and coverage. Percentages are ratios of period sums; inapplicable values are `null` or `[]`. The JSONL stream, CUR, FOCUS and `manifest.json` are unchanged. |
| 3.22 | 2026-12-19 | CUR 2.0 can replay an open billing period as a restated bill, opt-in via `output.cur.restated_bill.enabled` / `--restated-bill` (off by default). Each period is written as dated executions in AWS Data Exports' create-new delivery layout — `cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-00001.<codec>.parquet` plus a matching manifest that adds `executionId`, `snapshotTime`, `final` and `invoiced`. Snapshots follow a deterministic calendar schedule starting strictly after `max(period_start, sim_start)` (nothing is written before simulation start, and the schedule start instant itself is not emitted), plus a close snapshot and a final snapshot after `post_close_days`; a usage row is visible once `line_item_usage_end_date + lag(product_code) <= snapshotTime` (a flat `late_arrival_lag_hours` of 0–8760 hours, with per-product-code `service_lag_hours` overrides also bounded 0–8760), period-tail rows (credits, refunds, tax and support) appear only from the close snapshot onward, and non-final snapshots carry a null `bill_invoice_id`. The top-level manifest is a latest pointer to the final execution; `cur2_parquet_files` decides per billing period — default-layout periods read as before, while a restated period uses only its latest pointer and raises a clear error instead of globbing snapshots if it is missing — so `curgen query` sees only the final version, which is row-for-row identical to default output. `manifest.json` gains `output.cur.restated_bill` only when enabled; default-off output is byte-identical, and FOCUS output and ground truth are unchanged. |
| 3.21 | 2026-12-16 | Ground truth distinguishes normal demand variation from real cost changes. A `state_change` record with `cause: "demand"` now carries a `demand` object (the applied multiplier, each metered attribute's baseline and value, and the resource's hourly list cost at baseline versus current attributes). Every `hourly_checkpoint` gains `demand_variation_cost`, the sum across billable resources of the current-minus-baseline list cost, so `total_expected_cost - demand_variation_cost` is the baseline-demand bill. It is `0.0` when demand is disabled or nothing varies. Existing fields and record order are unchanged. |
| 3.20 | 2026-12-13 | AWS Support plan fees are simulated, opt-in via a scenario `support:` block. CUR 2.0 emits one `Usage` line per billing period (`AWSSupportDeveloper` / `AWSSupportBusiness` / `AWSSupportEnterprise`, usage type `Dollar`), computed from the period's gross AWS charges with the plan minimum; a declared EDP or private-rate discount nets the support line without changing the fee base. Ground truth adds the `support_charge` record type. FOCUS output is unchanged and does not include support. A run without a `support:` block is byte-identical. |
| 3.19 | 2026-12-13 | CUR 2.0 can emit split cost allocation data, opt-in via `output.split_cost_allocation` / `--split-cost-allocation` (off by default). An EKS node-group hour and an ECS-on-EC2 host hour each gain one zero-cost `AmazonEKS` / `AmazonECS` row per synthesized pod or task per vCPU and GB hour, filling the eleven `split_line_item_*` columns; the host rows themselves keep them null. The split is apportioned from each host hour's amortized (effective) cost, so commitment coverage is carried through, and its `net_` pair is apportioned from the net effective cost, so a declared EDP or private-pricing discount lowers the net split without moving the gross one; `Credit`, `Refund` and `Tax` rows never enter a host's cost basis. Invoice totals are unchanged and FOCUS output is unchanged; with the flag off the run writes the same rows and Parquet bytes as before (the eleven columns were already present as typed nulls, and only their `in_scope` metadata flips to `true`). `manifest.json` records the switch, which `--split-cost-allocation` / `--no-split-cost-allocation` override. |
| 3.18 | 2026-12-13 | EDP and private-pricing discounts are simulated: a scenario declares a `discount:` block (a default rate, per-service overrides and an `include_marketplace` opt-in). CUR 2.0 keeps the gross in `line_item_unblended_cost`, fills `discount_total_discount` and the `discount` map, makes every `*_net_*` column net of the rate and adds one negative `EdpDiscount` / `PrivateRateDiscount` line item per discounted charge (`discount` and `discount_total_discount` are now in scope); FOCUS bills the reduced price inside the charge, with `ListCost` staying public. Credits, refunds and tax compose with it: both of their bases are the charge after the discount. A run without a `discount:` block is unchanged. |
| 3.17 | 2026-12-13 | Credits, refunds and tax are simulated. A scenario declares them under `credits:`, `refunds:` and `tax:`; CUR 2.0 emits `Credit`, `Refund` and `Tax` line items (`line_item_tax_type` is now in scope), FOCUS emits `Credit`, `Adjustment` and `Tax` rows, and ground truth adds the `billing_adjustment` record type. All three compute the money with one shared function, so their totals reconcile. A run with none of the three lists is unchanged. |
| 3.16 | 2026-12-12 | FOCUS service identity now follows the AWS product code CUR 2.0 emits as `line_item_product_code`, as AWS's own FOCUS export does. EBS volumes, NAT Gateways and EKS node groups are all billed under `AmazonEC2`, so their `ServiceName`/`ServiceCategory`/`ServiceSubcategory` are now `Amazon Elastic Compute Cloud` / `Compute` / `Virtual Machines`, and their `SkuId` changes with the service-name input. Marketplace rows are unchanged. FOCUS also gains an opt-in daily granularity (`output.focus_granularity` / `--focus-granularity`), independent of `--fidelity`, and `manifest.json` records the effective `focus_granularity`. |
| 3.15 | 2026-12-10 | The manifest gains an additive top-level `output` block recording the run's effective output configuration after CLI overrides: `ground_truth_enabled`, `cur` (`aggregation_enabled`, `hourly_window_days`, `compression`), `focus_enabled`, the `focus_versions` actually written (empty when FOCUS is off) and the sorted run-relative `focus_files`. No existing key changes. |
| 3.14 | 2026-12-10 | CUR 2.0 data files name the codec actually written (`curgen-cur2-00001.<codec>.parquet`), selected by `output.cur.compression`; `zstd` at level 7 remains the default, so default output is byte-identical. The manifest needs no new field because `dataFiles` follows the path, and FOCUS output is unchanged. |
| 3.13 | 2026-12-10 | FOCUS output is version-selectable: spec versions 1.4 and 1.5, with 1.5 the default, via `--focus-version` / `output.focus_versions`. One file and one manifest per requested version, sharing the existing monthly partition directories; a run may write either or both from one ledger expansion. `curgen query` gains `focus_v1_4` / `focus_v1_5` views and points `focus` at the highest version present. Default FOCUS filenames now carry `v1_5`; `curgen-focus-v1_4.parquet` is written only when 1.4 is requested. |
| 3.12 | 2026-12-09 | `line_item_line_item_description` is populated on every CUR 2.0 row, not only commitment rows. Usage rows carry an AWS-style description built from the row's rate, unit and product attributes (`$0.096 per On Demand Linux m5.large Instance Hour`); commitment rows keep their own text. EC2 instance hours carry AWS's platform operation code (`RunInstances:0002` for Windows, `RunInstances:0010` RHEL, `RunInstances:000g` SUSE). Costs and row counts are unchanged. |
| 3.11 | 2026-12-09 | EBS storage, IOPS and throughput line items bill under `AmazonEC2`, as in AWS, instead of a separate, non-AWS EBS product code; they keep product family `Storage` while EC2 instance rows stay `Compute Instance`. Usage types, prices and FOCUS output are unchanged. |
| 3.10 | 2026-12-08 | AWS Marketplace subscriptions (`marketplace_subscriptions:` in the scenario). CUR 2.0 bills them under `bill_billing_entity = "AWS Marketplace"` with the seller as `line_item_legal_entity` and adds a `product_name` key to their `product` map; FOCUS renders them with the seller as `ServiceProviderName`; Ground Truth adds `marketplace_subscription` state changes, the `marketplace_charge` record type and the `marketplace_cost` checkpoint field. A run without subscriptions is unchanged. |
| 3.9 | 2026-12-07 | FOCUS v1.4 is no longer experimental. It stays opt-in (`--focus`), and its contract now covers the populated columns, the four commitment charge shapes and reconciliation with CUR 2.0. What it does not model is listed in [Known gaps](#known-gaps). No output change. |
| 3.8 | 2026-12-07 | Reserved Instances and Savings Plans are simulated end to end. CUR 2.0 now populates 101 of 131 pinned columns (all `reservation_*`, `savings_plan_*` and `pricing_*` columns) and emits the commitment line-item types; FOCUS v1.4 now populates 55 of 65, with the four commitment charge shapes; Ground Truth adds eight cost/coverage fields to `hourly_checkpoint` and the `commitment_purchase` / `commitment_expiration` record types. |
| 3.7 | 2026-12-06 | FOCUS v1.4 is now streamed and partitioned by calendar month like CUR 2.0 (`focus/data/BILLING_PERIOD=...` + per-month manifest); the single-file layout is retired; `curgen query` globs all partitions into the `focus` view; FOCUS remains hourly. |
| 3.6 | 2026-12-06 | FOCUS v1.4 now populates 48 of 65 columns: SKU identity (`SkuId`, `SkuMeter`, `SkuPriceId`, `SkuPriceDetails`), billing/sub-account names and types, host provider, invoice detail IDs, pricing category and unit prices, region display names, availability zones, resource names, charge descriptions and FOCUS unit spellings. `ChargeClass` remains null (no corrections); the 16 commitment/capacity-allocation/contract columns remain null. |
| 3.5 | 2026-11-08 | CUR 2.0 tag maps use AWS's key prefixes (`user_` in `resource_tags`, `resourceTags/` in `tags`); the `product` map and the derived product/pricing columns (SKU, rate IDs, location, operation, unit, instance family, product family, legal entity, availability zone) are populated; CloudFront data-transfer usage is hourly, not the monthly total repeated; 30 commitment/split-cost/tax/transfer columns are marked out of scope. |
| 3.4 | 2026-10-17 | FOCUS v1.4 is reachable: `curgen run --focus` / `output.focus_enabled`. FOCUS `BillingPeriodStart`/`End`/`InvoiceId` are per calendar month, matching CUR. FOCUS no longer bills the partial hour a resource launched in. `curgen query` runs in UTC. |
| 3.3 | 2026-10-17 | `--fidelity aggregated` / `output.cur.aggregation_enabled` work: usage before the last `hourly_window_days` days is rolled up to daily rows (see §Daily aggregation). `full` is the default. |
| 3.2 | 2026-10-17 | CUR 2.0 is partitioned by calendar-month billing period, in the AWS export layout: `cur2/data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.zstd.parquet` plus a manifest per month under `cur2/metadata/`. `bill_billing_period_*` are calendar-month bounds and `bill_invoice_id` is per month. Replaces the single `cur2/curgen-cur2.parquet`. |
| 3.1 | 2026-09-17 | Removed CloudTrail and Inventory outputs (and the `--with-cloudtrail`/`--with-inventory` flags) entirely; the last commit containing them is tagged `pre-cloudtrail-inventory-removal`. Sections renumbered. |
| 3.0 | 2026-09-14 | Migrated to CUR (Cost and Usage Report) 2.0 Parquet as the sole CUR output (pinned 131-column schema); removed the CSV format, the separate hourly/daily aggregated-Parquet format, and `output.cur.format`/`--cur-format`/`aggregation_enabled`/`hourly_window_days`, none of which exist anymore. Documented the (unit-tested but not CLI-wired) FOCUS v1.4 output. |
| 2.0 | 2025-02-04 | Added Parquet CUR format, aggregation support, scale optimizations |
| 1.0 | 2025-01-15 | Initial specification |

---

## Directory Structure

`{output_dir}` below is **one run's directory**, not the `--output` value you passed.
`curgen run` creates a fresh subdirectory per run — `<output>/<scenario_name>_<UTC timestamp>/` —
so successive runs accumulate side by side. Every path in this document, and the argument to
`curgen query`, is relative to that run directory. Passing the parent `--output` directory to
`curgen query` will not find the Parquet file.

```
{output_dir}/
├── cur2/                              # always written
│   ├── data/BILLING_PERIOD={YYYY-MM}/
│   │   └── curgen-cur2-00001.<codec>.parquet   # one per calendar month; codec from output.cur.compression
│   └── metadata/BILLING_PERIOD={YYYY-MM}/
│       └── curgen-cur2-Manifest.json
├── focus/                             # only with --focus (§1b)
│   ├── data/BILLING_PERIOD={YYYY-MM}/
│   │   ├── curgen-focus-v1_2.<codec>.parquet   # only when 1.2 is requested
│   │   ├── curgen-focus-v1_4.<codec>.parquet   # only when 1.4 is requested
│   │   └── curgen-focus-v1_5.<codec>.parquet   # the default; one file per version per month; codec from output.focus.compression
│   ├── metadata/BILLING_PERIOD={YYYY-MM}/
│   │   ├── curgen-focus-Manifest-v1_2.json
│   │   ├── curgen-focus-Manifest-v1_4.json
│   │   └── curgen-focus-Manifest-v1_5.json
│   └── README.md
├── ground_truth/                      # unless --no-ground-truth
│   ├── ground_truth_{YYYY-MM-DD}.jsonl
│   ├── anomalies.json                 # only when the scenario defines `anomalies`
│   ├── tag_truth.json                 # only when the scenario declares tagging_policy
│   └── contract_truth.json            # only when the run has a contract feature
└── manifest.json                      # always written
```

CUR 2.0 is always registered. Ground truth is registered by default and is skipped when `--no-ground-truth` is passed or the scenario sets `output.ground_truth_enabled: false`; this removes the per-hour full re-pricing of every resource (~27% of runtime) and does not change CUR output, which is rendered from the interval ledger rather than from ground truth. CloudTrail and Inventory outputs were removed in spec 3.1 (recoverable from git tag `pre-cloudtrail-inventory-removal`). There is no separate "standard" vs. "scale" output mode and no CSV CUR format — CUR 2.0 Parquet is the only CUR format CURGen emits, at any scale.

The `cur2/` tree above is the default layout. With `output.cur.restated_bill.enabled` (or `--restated-bill`), `cur2/` switches to the create-new execution-folder layout under [Restated bill (opt-in)](#restated-bill-opt-in): there is no bare data file at the path above, and the top-level per-period manifest becomes a latest pointer to the final execution.

---

## 1. Cost and Usage Report (CUR 2.0)

CURGen emits exactly one CUR format: **CUR 2.0 Parquet**. There is no CSV output. Hourly and daily rows share one file per billing period, rather than separate hourly and daily files as in versions before 3.0.

### Path Pattern
```
cur2/data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.<codec>.parquet
cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json
```

Always registered on `curgen run` (`CUR2Observer`, `src/curgen/observers/cur2.py`) — not opt-in.

The layout follows the [AWS CUR 2.0 export](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-export-delivery.html), with `curgen-cur2` as the export name. There are two deliberate differences. AWS always names a chunk `<export-name>-<NNNNN>.snappy.parquet`; CURGen names the codec it actually wrote, so a default run's file says `zstd` while a `snappy` run matches AWS's naming. And CURGen always writes exactly one chunk per month.

### Billing periods

AWS bills by calendar month, and so does CURGen:

- **Partitions.** There is one partition per calendar month that the simulation window `[start, end)` overlaps. Every such month gets a data file and a manifest, even if no usage falls in it. A run that ends exactly at a month boundary does not create the next month. A run with no billable usage still writes a schema-only file for its first month.
- **Row placement.** A row belongs to the month its `line_item_usage_start_date` falls in. Usage rows are hourly or daily and months start on the hour, so no usage row spans two months. The upfront reservation `Fee` is the exception: its interval is the whole term, and it belongs to the month of the purchase.
- **`bill_billing_period_start_date` / `bill_billing_period_end_date`.** These are the full calendar month (first of the month 00:00 UTC to the first of the next month), even when the run covers only part of it.
- **`bill_invoice_id`.** A stable 10-digit number with no leading zero, derived from the scenario seed, the billing period's month and the invoice's identity. A period has one invoice for the plain monthly AWS bill (`Anniversary`, `AWS`, no seller), one for refunds (`Refund`), one for AWS purchases (the upfront reservation `Fee` and its discount row, `Purchase`), and one per seller for Marketplace usage, Marketplace fees (`Purchase`) and Marketplace tax; the plain AWS bill keeps the ID it always had. FOCUS `InvoiceId` carries the same value as the matching CUR row, and `InvoiceDetailId` is unique across the period.
- **`bill_invoicing_entity`.** `Amazon Web Services, Inc.` on every row.
- **`identity_line_item_id`.** A 52-character lowercase base32 SHA-256 of the charge's canonical identity: line item type, billing entity, payer account, usage account, product code, usage type, operation, resource ID, Availability Zone, commitment ARN, split parent resource ID, rate (omitted for Spot), and description only when there is no resource ID. The hash does not include the time interval, so a charge keeps its ID across hours, billing periods and restated-bill snapshots. `(identity_line_item_id, identity_time_interval)` is unique within a billing period; the ID alone is not. Two identical charges in the same interval get different IDs from an occurrence number appended to the identity before hashing.

Each `curgen-cur2-Manifest.json` holds exactly these keys:

| Field | Meaning |
|---|---|
| `executionId` | A UUID derived deterministically from the seed and billing period |
| `exportArn` | `arn:aws:bcm-data-exports:us-east-1:<payer account of the first declared account>:export/curgen-cur2-<uuid>`, deterministic from the seed |
| `columns` | `[{"name", "type"}]` for every column in file order; `type` is one of `string`, `double`, `timestamp` or `map` |
| `dataFiles` | That month's data files as full URIs, `s3://curgen-example-bucket/curgen-cur2/data/BILLING_PERIOD=YYYY-MM/<file>` |
| `additionalOutputFiles` | `[]` |
| `additionalInfo` | `{"rowCount": n}`, the total rows in `dataFiles` |

There is no `billingPeriod` key: the period is the folder name. The part of a data-file URI after `curgen-cur2/` is the path under the run's `cur2/` directory, so `s3://curgen-example-bucket/curgen-cur2/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet` maps to `<run>/cur2/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet`. Read `dataFiles` rather than globbing, as AWS recommends.

**Reading a partitioned directory.** pyarrow, Polars and DuckDB read a `BILLING_PERIOD=` directory as a hive partition by default, which adds a `BILLING_PERIOD` column that isn't in the pinned schema. Turn that off if you need exactly the pinned schema: pyarrow `partitioning=None`, DuckDB `hive_partitioning=false`. `curgen query` already does.

### Daily aggregation

Off by default (`--fidelity full`). Turn it on with `--fidelity aggregated` or with `output.cur.aggregation_enabled: true`; the flag wins when both are given.

- **Cutoff.** Usage starting before midnight UTC of the simulation end, minus `output.cur.hourly_window_days` days, is rolled up. Everything from the cutoff on stays hourly. If the window covers the whole run, the output is byte-identical to `full`.
- **One daily row** per UTC day, for each distinct combination of: resource, account, region, product code, usage type, operation, rate, pricing unit, the product attributes (instance type, volume type, memory, billing mode, load-balancer type), and tag set.
  - A tag change or a price change mid-day therefore gives two rows. Each keeps its own tags and has `line_item_unblended_cost == line_item_usage_amount × line_item_unblended_rate`.
  - A stop and restart with the same tags and rate stays one row.
- **Amounts and cost** are the day's sums. The rate is unchanged.
- **`line_item_usage_start_date` / `_end_date`** (and `identity_time_interval`) cover the hours actually billed that day, not the whole day. A run starting at 20:00 gives `20:00 → 00:00`. No row starts before the simulation, and none crosses a month.
- **Order.** Daily rows come first in each billing period's file, then the hourly rows. Both are sorted by usage start, with tie-breakers that make the row order, and with it duplicate-identity occurrence numbering, deterministic.

**Commitments under aggregation.** Commitment coverage is still decided hour by hour over the whole period; `--fidelity aggregated` only changes rendering. Pre-cutoff rows roll up day-aligned across every non-additive dimension plus the tag set, so a day of steady usage and coverage collapses to one row for that combination; `SavingsPlanNegation` rows, already aggregated by SKU, roll up per day the same way. `Fee` and `SavingsPlanUpfrontFee` are point events and pass through unaggregated, and `RIFee` stays one monthly row per reservation. A summed nullable column stays null when every hourly value behind it is null. Reservation tallies and `RIFee` amounts are identical at every fidelity.

**This is a CURGen extension.** An AWS CUR 2.0 export has a single time granularity: hourly, daily or monthly. `--fidelity aggregated` mixes daily and hourly rows in one file; a consumer that assumes every row is one hour long will misread it. For one granularity throughout, use `full` or `--cur-granularity daily`.

### Uniform daily output

`--cur-granularity daily` (or `output.cur.granularity: daily`) rolls **every** hourly row up to its UTC day, in every billing period, so the file has one time granularity throughout. `hourly` is the default and keeps the output above, including the mixed `--fidelity aggregated` file.

- **Precedence.** `daily` wins over `--fidelity aggregated` and `output.cur.aggregation_enabled`; `output.cur.hourly_window_days` then has no effect. `--cur-granularity` overrides `output.cur.granularity` either way.
- **The same daily row shape as aggregation.** Resource usage, commitment-covered usage, unused commitment and hourly recurring fees roll up to one row per UTC day per distinct combination of resource, account, region, product, usage type, operation, rate, pricing unit, product attributes, line item type, pricing term, discount rate and tag set. A mid-day tag, rate or commitment change stays separate rows within that day, each clamped to its own hours. Days never cross; a row's `line_item_usage_start_date`/`_end_date` cover only the hours billed that day.
- **Split cost allocation rows roll up too.** With `output.split_cost_allocation` on, the zero-cost `AmazonEKS`/`AmazonECS` rows are rolled to the same UTC day as their host's rows. Their additive usage and cost columns are summed exactly and `split_line_item_split_usage_ratio` is recomputed for the day (the day's split usage over the host dimension's capacity for the hours that had rows), so a day of split rows still reconciles against the host day's amortized cost.
- **Non-hourly rows pass through.** `Fee`, `SavingsPlanUpfrontFee`, `RIFee`, credits, refunds, tax, support and monthly Marketplace fees are already one-off or longer rows and are not merged. Discount line items are generated for the rolled-up charges, so they share their charge's interval.
- **Totals reconcile with hourly.** For each line-item type, account, product, usage type, resource and UTC day, the summed costs and quantities equal the hourly run's to float tolerance, and a nullable column is null exactly when every hourly row in the group was null. Order, and with it duplicate-identity occurrence numbering, remain deterministic.
- **Restated bills compose.** A restated-bill execution filters daily rows by their daily `line_item_usage_end_date`, and the final execution is row-for-row the same as a daily run without restatement.
- **`manifest.json`** gains `output.cur.granularity: "daily"` only when the run used daily granularity; the default hourly run's manifest is unchanged.

### Rendering Model

`CUR2Observer` is **ledger-driven**, not event-driven: `on_state_change`, `on_hour_boundary`, and `on_tag_change` are no-ops. The director closes every open billing interval at simulation end. Only then does `finalize()` render the closed-interval ledger per billing period. With `--jobs` above 1, several periods render and write their own files concurrently on worker threads (submitted in period order), while one worker keeps the sequential loop. Within a period it still emits daily rollups first (when aggregating), then hourly rows one window of hours at a time. Each block is rendered 65,536 rows at a time and streamed to that month's file. Each concurrent period holds its own bounded writer and render buffers, but no step holds the whole run's hourly rows at once.

### Schema

The schema is **pinned as committed data** in `schemas/cur2_columns.json` and built by `curgen.schemas.cur2_schema()` — it is never hand-derived in code, so that file is the source of truth, not this document. Every column is written to the file, in pinned order, which is alphabetical by column name (plain ASCII sort). Columns CURGen doesn't populate are still present and typed (CUR 2.0 consumers expect the full data dictionary, not a subset).

**Column conventions.** These follow `schemas/cur2_columns.json`:

- Columns are ordered alphabetically by name.
- Timestamps are Parquet `INT64` microsecond timestamps without a timezone annotation, holding the UTC wall-clock value.
- Columns marked `nullable: false` are never null: an inapplicable number is `0.0` and the five non-nullable reservation string columns are `""` when blank. The generated [schema reference](reference/schema.md) shows each column's nullability.
- Every other string column writes a blank as null, never `""`.
- Every map column (`cost_category`, `product`, `resource_tags`, `tags`, `discount`) is never null: a row with nothing to say carries an empty map.

Which columns CURGen populates, and how many, is generated from that pinned file into the [schema reference](reference/schema.md): it lists every column with its type, nullability, scope and description, so a scope change shows up there rather than in a hand-maintained table here. In outline: cost, rate, usage, resource, pricing, commitment, capacity reservation, discount and tag columns are populated; the columns still out of scope are never populated and stay typed nulls, for the reasons given in [Limitations](limitations.md#out-of-scope-columns). The `capacity_reservation_*` columns carry values only on [capacity reservation rows](#ec2-capacity-reservations). `cost_category` and `line_item_iam_principal` carry values only when a scenario declares [cost categories](#cost-categories) or a [Bedrock caller](#bedrock-callers). The six `product_from_*` / `product_to_*` columns carry values only on data transfer rows: [internet transfer](#data-transfer-endpoints) from S3 and CloudFront, and scenario-declared [inter-AZ](scenarios.md#inter-az-data-transfer) and [inter-region](scenarios.md#inter-region-data-transfer) flows. The eleven `split_line_item_*` columns are in scope but carry values only on the opt-in split cost rows, so a default run leaves them null (see [Split cost allocation](#split-cost-allocation-opt-in)).

### EC2 Spot usage

Spot instances use `line_item_usage_type` `SpotUsage:<instance-type>` (with the usual region prefix outside us-east-1) and `line_item_line_item_type` `Usage`. The operation carries AWS's documented `:SVnnn` suffix after the platform code, for example `RunInstances:0010:SV006`; the number is approximate, derived from the Availability Zone letter (`a` = 1). `line_item_unblended_cost` is at the Spot rate, and `line_item_unblended_rate`, `line_item_blended_rate` and `line_item_net_unblended_rate` are null; `pricing_public_on_demand_cost` and `pricing_public_on_demand_rate` stay at the on-demand rate for the same type, OS and tenancy. The description follows AWS's Spot wording (`$0.034 per Spot Linux m5.large Instance Hour`). A daily Spot price change closes one interval at each UTC midnight and opens the next, so CUR rows carry one rate per day and a daily rollup splits on that rate.

`pricing_term` is `Spot` and `pricing_purchase_option` is null. The `product` map carries `marketoption` = `Spot` and `equivalentondemandsku`, the `product_sku` an On-Demand row of the same type, region and platform has. Rate × quantity therefore does not apply to a Spot row: divide `line_item_unblended_cost` by `line_item_usage_amount` for the hourly price. AWS's published CUR queries find Spot by `line_item_usage_type` (`%SpotUsage%`) and compute savings from `pricing_public_on_demand_cost`, which both still work. Spot rows are never covered by a Reserved Instance or Savings Plan.

### EC2 capacity reservations

An On-Demand Capacity Reservation adds two rows an hour, both with its ARN as the resource ID, and marks the usage of every instance that fills it:

| `line_item_usage_type` | `capacity_reservation_capacity_reservation_status` | Resource | Quantity | Cost |
|---|---|---|---|---|
| `Reservation:<type>` | `Reserved` | The reservation | Instances reserved | `0` |
| `UnusedBox:<type>` | `Unused` | The reservation | Reserved and not used; no row when that is zero | On-Demand rate |
| `BoxUsage:<type>` | `Used` | The instance | `1` | On-Demand rate, or covered by a commitment |

- **Identity.** All three carry `capacity_reservation_capacity_reservation_arn` (`arn:aws:ec2:<region>:<account>:capacity-reservation/cr-…`) and `capacity_reservation_capacity_reservation_type` `ODCR`. The three columns are null on every other row.
- **`Used` + `Unused` = `Reserved`** in every hour, so summing usage amounts over all three counts the capacity twice. Filter on the status first.
- **Product.** `product_sku` differs per usage type. The `product` map's `capacitystatus` is `AllocatedCapacityReservation` on `Reservation`, `UnusedCapacityReservation` on `UnusedBox` and `Used` on `BoxUsage`. Descriptions follow AWS's, for example `$0.096 per Unused Reservation Linux m5.large Instance Hour`.
- **Commitments.** A regional Reserved Instance or a Savings Plan covers `UnusedBox` hours once running instances are served; the covered row keeps its usage type and status. A zonal Reserved Instance does not cover them.
- **Entering or leaving.** An instance has separate rows for the hours inside and outside a reservation, in a daily rollup too.

### EBS snapshots

A snapshot bills under `AmazonEC2` with its ARN (`arn:aws:ec2:<region>::snapshot/snap-…`) as the resource ID. Usage types have the usual region prefix outside us-east-1:

| `line_item_usage_type` | `pricing_unit` | When | Quantity |
|---|---|---|---|
| `EBS:SnapshotUsage` | `GB-Mo` | Every hour in the standard tier, or restored to it | GB stored / 730 |
| `EBS:SnapshotArchiveStorage` | `GB-Mo` | Every hour in the archive tier | GB of the full copy / 730 |
| `EBS:SnapshotArchiveRetrieval` | `GB` | Once, in the hour of a restore | GB of the full copy |
| `EBS:SnapshotArchiveEarlyDelete` | `GB-Mo` | Once, in the hour it leaves the archive before 90 days | GB × hours left / 720 |

- **Zone.** A snapshot is regional, so `line_item_availability_zone` and FOCUS `AvailabilityZone` are null.
- **After deletion.** Deleting an archived snapshot early writes its early-delete row in the hour of the deletion, when it no longer has a storage row.
- **Operation.** `line_item_operation` is `CreateSnapshot` on `EBS:SnapshotUsage` and empty on the three archive charges, where FOCUS 1.2 `x_Operation` is null.
- **Assumed values** are listed in [Limitations](limitations.md#cost-model).

### Monthly volume tiers

AWS prices some meters by monthly volume. CURGen bills these at the published tiers:

| Usage | Usage type | Counted per |
|---|---|---|
| API Gateway requests and WebSocket messages | `ApiGatewayRequest`, `ApiGatewayHttpRequest`, `ApiGatewayMessage` | Region |
| CloudFront data transfer | `<edge>-DataTransfer-Out-Bytes` | Edge geography |
| S3 data transfer out to the internet | `DataTransfer-Out-Bytes` | Region |
| S3 storage in `STANDARD`, and in Intelligent-Tiering's Frequent Access tier | `TimedStorage-ByteHrs`, `TimedStorage-INT-FA-ByteHrs` (each counted separately) | Region |
| Interface endpoint data processing | `VpcEndpoint-Bytes` | Region |
| CloudWatch custom metrics, in metric-months | `CW:MetricMonitorUsage` | Region |

- **The count is shared.** It adds up every account in the run, as AWS does for accounts on one
  bill, and starts again at each UTC month. A resource can therefore change rate because of what
  another one used.
- **Each hour is billed at the tier the month has reached.** In the hour that crosses a boundary,
  every resource using the meter has one row per tier, split in the same proportion.
- **What identifies a tier.** `line_item_unblended_rate`, `pricing_rate_code` and
  `pricing_rate_id` differ by tier (`SkuPriceId` and the unit prices in FOCUS). `product_sku` and
  `SkuId` do not.

The rates and boundaries are in the [pricing reference](reference/pricing.md). See
[Limitations](limitations.md) for the tiers that are not modelled.

### S3 usage types

Besides storage, requests and data transfer, a bucket can have these rows. Usage types have the
region's prefix outside us-east-1.

| Charge | Usage type | Unit | Operation |
|---|---|---|---|
| Intelligent-Tiering storage below Frequent Access | `TimedStorage-INT-IA-ByteHrs`, `TimedStorage-INT-AIA-ByteHrs` | `GB-Mo` | `StandardStorage` |
| Intelligent-Tiering archive storage | `TimedStorage-INT-AA-ByteHrs`, `TimedStorage-INT-DAA-ByteHrs` | `GB-Mo` | `IntelligentTieringAAStorage`, `IntelligentTieringDAAStorage` |
| Intelligent-Tiering monitoring | `Monitoring-Automation-INT` | `Objects` | blank |
| Retrieval from `STANDARD_IA`, `ONEZONE_IA`, `GLACIER_IR` | `Retrieval-SIA`, `Retrieval-ZIA`, `Retrieval-GIR` | `GB` | `GetObject` |
| Retrieval from `GLACIER` | `Standard-Retrieval-Bytes`, or `Bulk-Retrieval-Bytes` at a rate of zero | `GB` | `RestoreObject` |
| Early deletion | `EarlyDelete-SIA`, `EarlyDelete-ZIA`, `EarlyDelete-GIR`, `EarlyDelete-ByteHrs` (`GLACIER`) | `GB-Mo` | blank |
| Lifecycle transition into `STANDARD_IA`, `ONEZONE_IA`, `INTELLIGENT_TIERING`, `GLACIER_IR` | `Requests-Tier4` | `Requests` | `S3-SIATransition`, `S3-ZIATransition`, `S3-INTTransition`, `S3-GIRTransition` |
| Lifecycle transition into `GLACIER`, `DEEP_ARCHIVE` | `Requests-Tier3` | `Requests` | `S3-GlacierTransition`, `S3-GDATransition` |

- **Early deletion and transitions are billed once**, in the first hour after the change. An
  early-delete quantity is the data that left times what was left of the class's minimum duration.
- **Fee rows** (monitoring, early deletion and `GLACIER` retrieval) fill `product_fee_code` and
  `product_fee_description`. Like AWS's price list, most have no `product_product_family`.
- **In FOCUS**, `SkuMeter` is `Data Retrieval`, `Early Deletion`, `Object Monitoring` or
  `Lifecycle Transitions`, and an Intelligent-Tiering tier below Frequent Access has
  `x_AccessTier` in `SkuPriceDetails`.
- **Operations AWS's price list leaves blank.** It names none for storage, `Retrieval-*`, monitoring
  or early deletion. `StandardStorage` and `GetObject` are what CURGen writes on other S3 rows, and
  the two archive-tier operations come from the price descriptions.

### Commitment line items

`line_item_line_item_type` separates uncovered usage from commitment fees and covered usage:

| Line item type | What the row carries |
|---|---|
| `Usage` | Usage billed at the public On-Demand rate — everything the commitments did not cover |
| `DiscountedUsage` | Instance usage covered by a Reserved Instance, with `reservation_effective_cost` (the amortized cost), the reservation's ARN/term/payment option and its unused-quantity fields. `reservation_start_time`, `reservation_end_time` and `reservation_modification_status` are blank. Description `<service description>, <instance type> reserved instance applied` |
| `SavingsPlanCoveredUsage` | Usage covered by a Savings Plan, one row per resource; the row carries the public On-Demand cost before the Plan discount, plus the `savings_plan_*` identity, term and rate fields |
| `SavingsPlanNegation` | The offset to the covered usage, [aggregated](#savings-plan-negation) rather than one row per resource |
| `RIFee` | The reservation's recurring fee for the billing period (and the amortized-upfront fee), including the portion no instance used. Carries the covered product's operation, `line_item_unblended_rate` = cost / `line_item_usage_amount` (zero on an all-upfront reservation), its normalization factor and normalized usage amount, `reservation_modification_status` `Original`, an interval ending 23:59:59 on the last day of the billing period (or one second before the reservation ends or the run stops), and an AWS-style description such as `USD 0.026 hourly fee per Linux/UNIX (Amazon VPC), c5.large instance` |
| `Fee` | A one-time [upfront reservation payment](#upfront-reservation-fee), description `Upfront fee for Reserved Instance <instance-type>` |
| `SavingsPlanRecurringFee` | The Savings Plan's recurring charge for the hour: quantity `1` `Hrs` and `line_item_unblended_rate` = the hourly recurring fee, so rate × quantity = cost (rate 0 on an All Upfront plan). Usage type `ComputeSP:<term><payment-option>` for a Compute plan (no region prefix), or `<region-prefix>-EC2SP:<family>.<term><payment-option>` for an EC2 Instance plan; description such as `1 year Partial Upfront Compute Savings Plan` |
| `SavingsPlanUpfrontFee` | A one-time upfront Savings Plan payment: quantity `1` `Quantity`, rate = cost, the same usage-type form, and description such as `USD $43.80 one-time fee for 1 year Partial Upfront Compute Savings Plans ID: 70352035` (two decimals, no thousands separator) |

**Savings Plan fee shape.** `SavingsPlanRecurringFee` has quantity `1`, unit `Hrs`, and the hourly recurring fee as both rate and cost. An All Upfront plan still has the row every hour, with a rate and cost of `0`, as in the FinOps Foundation's public [sample of an AWS FOCUS export](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data).

The `SavingsPlanUpfrontFee` description follows the examples on AWS's [Savings Plans page](https://docs.aws.amazon.com/cur/latest/userguide/cur-sp.html). An EC2 Instance plan reads `USD $43.80 one-time fee for 3-year Partial Upfront us-east-2 T3 Instance Type EC2 Savings Plans ID: 12355516`; AWS's example says `Any Region` where CURGen names the plan's region, because an EC2 Instance plan covers only one. The plan ID is an eight-digit number derived from the plan's ARN, so it is the same on every run.

AWS does not publish the rest of the upfront row, and the sample has no such row, so these values are assumptions: quantity `1`, unit `Quantity`, a rate equal to the cost, the usage type, the plan's region (none for a Compute plan), and an interval of one hour.

#### Upfront reservation fee

The `Fee` row for an upfront reservation payment is a purchase, not an hour of usage:

- `bill_bill_type` is `Purchase`, with its own `bill_invoice_id`; the matching FOCUS purchase row carries the same `InvoiceId`.
- The interval is the whole term, from the purchase to the start plus the term. It belongs to the billing period of the purchase.
- `line_item_usage_amount` is the number of reservations, `reservation_units_per_reservation` the hours in the term (8760 for one year) and `reservation_total_reserved_units` the product of the two.
- `line_item_unblended_rate`, `line_item_blended_rate`, `line_item_net_unblended_rate`, `pricing_term`, `pricing_unit`, `pricing_rate_code`, `pricing_rate_id`, `pricing_public_on_demand_rate`, `product_servicecode`, `product_usagetype` and `product_product_family` are blank.
- A declared [`discount`](#discounts)'s line item for the fee has the same interval, bill type, invoice and blank columns.

#### Convertible exchange

An exchange replaces one or more convertible reservations with a new one, with its own ID, ARN and subscription ID:

- **True-up.** When the new reservation carries more upfront value than was left on the old ones, the difference is an upfront `Fee` row at the exchange. `line_item_unblended_cost` is the true-up, while `reservation_upfront_value` is the new reservation's whole prorated upfront value. The interval and `reservation_units_per_reservation` cover the hours left in the term, not a full term. No true-up, no `Fee` row.
- **`RIFee`.** In the billing period of the exchange the old reservation's row stops at the exchange and the new one's starts there. `reservation_upfront_value` on the new one is the prorated upfront value, amortized over the hours left at the same hourly amount a full-term purchase has.
- **Times.** The old reservation's `reservation_end_time` is one second before the exchange, from the period of the exchange on; earlier periods show the end that was bought. The new one starts at the exchange and ends when the old one would have, or the last of them after a merge.

In FOCUS the true-up is the `Purchase` row with `ChargeFrequency` `One-Time`. Its charge period and `CommitmentDiscountQuantity` cover the hours left.

#### DynamoDB reserved capacity

Reserved capacity bills with the same line item types as a Reserved Instance:

- Covered `ReadCapacityUnit-Hrs` and `WriteCapacityUnit-Hrs` hours are `DiscountedUsage`. A table whose capacity is partly covered has a `DiscountedUsage` and a `Usage` row in the same hour. A Standard-IA table's `IA-` capacity is always `Usage`.
- `RIFee` and `Fee` have usage type `HeavyUsage:dynamodb.read` or `HeavyUsage:dynamodb.write` and purchase option `Heavy Utilization` (`Partial Upfront` in `ap-southeast-6`). `reservation_number_of_reservations` is the capacity units reserved.
- Capacity units have no size, so the normalization factor is `0.0` and the normalized reservation columns are blank. In FOCUS, `CommitmentDiscountUnit` is the capacity unit instead of `Normalized Units`.

#### Savings Plan negation

`SavingsPlanCoveredUsage` is one row per resource. `SavingsPlanNegation` is one row per hour (per day in a daily rollup) for each combination of usage account, plan ARN, `product_sku` (product code, usage type and operation), Availability Zone, On-Demand rate and discount rate.

- `line_item_resource_id`, `resource_tags`, `tags` and `pricing_rate_code` are blank.
- `line_item_unblended_rate` is the negated On-Demand rate and `line_item_usage_amount` the summed covered quantity. `pricing_public_on_demand_rate` is the On-Demand rate, while `pricing_public_on_demand_cost`, `savings_plan_savings_plan_rate` and `savings_plan_savings_plan_effective_cost` are `0`.
- The description is `SavingsPlanNegation used by AccountId : <account id> and UsageSku : <product_sku>`.

#### Commitment identifiers, times and product columns

- `reservation_start_time`, `reservation_end_time`, `savings_plan_start_time` and `savings_plan_end_time` are text with milliseconds, for example `2025-01-15T09:30:00.000Z`. The end time is the start plus the term minus one second, including for a commitment that stops applying earlier.
- A reservation ARN is `arn:aws:rds:<region>:<account>:ri:<id>` for RDS and `arn:aws:<service>:<region>:<account>:reserved-instances/<id>` otherwise, where OpenSearch's service segment is `es`. FOCUS and ground truth carry the same ARN.
- `reservation_subscription_id` is filled on reservation rows and blank on every Savings Plan row type and on `Tax`.
- On `SavingsPlanCoveredUsage` and `SavingsPlanNegation`, `pricing_purchase_option`, `pricing_offering_class` and `pricing_lease_contract_length` are blank; the `savings_plan_*` columns carry the plan's option and term.
- `savings_plan_region` is `Any` for a Compute Savings Plan and the region code for an EC2 Instance Savings Plan, on every Savings Plan row type.
- `SavingsPlanRecurringFee` has `pricing_offering_class` `standard`, a blank operation and region code, `product_location` `Any`, `product_location_type` `AWS Region`, `region` `global` in the `product` map and `product_product_family` `ComputeSavingsPlans`.

**Pricing term.** `pricing_term` is `OnDemand` on `Usage`, `SavingsPlanCoveredUsage` and `SavingsPlanNegation` rows, `Reserved` on `DiscountedUsage`, `RIFee` and Savings Plan fee rows, blank on the upfront reservation `Fee`, and `Spot` on EC2 Spot usage. There is no Savings Plan term: find those rows by `line_item_line_item_type` or `savings_plan_savings_plan_a_r_n`.

**Precedence.** Within each UTC hour, usage is matched to at most one commitment, in this order: zonal Reserved Instance → regional size-flexible Reserved Instance → EC2 Instance Savings Plan → Compute Savings Plan → public On-Demand. Each tier sees only what the earlier tiers left uncovered, so a row is never split between two commitments.

**Owner and payer.** The owner account is served first. Linked accounts that share a payer draw on the remaining commitment only when commitment sharing is enabled; otherwise their usage falls through to the next tier.

**Conservation.** Three identities hold in every run:

- For each hour, usage account, `product_sku` and operation, the `SavingsPlanNegation` total is exactly minus the `SavingsPlanCoveredUsage` total.
- The hour's used commitment plus its unused remainder equals the plan's hourly commitment; used commitment is `savings_plan_used_commitment`, and the unused remainder is the hourly commitment minus it.
- Across a billing period, the sum of `DiscountedUsage.reservation_effective_cost` plus `RIFee`'s unused recurring and unused amortized-upfront amounts equals that period's `RIFee` recurring plus amortized-upfront fee.

**Normalization.** Uncovered `Usage` rows for EC2 `BoxUsage` instance hours and RDS instance hours (`pricing_unit` `Hrs`) carry `line_item_normalization_factor` and `line_item_normalized_usage_amount` = factor × `line_item_usage_amount`; RDS Multi-AZ rows double the factor. Spot rows, non-instance rows and a type with no published factor carry `0.0` for both (they are non-nullable). Commitment-covered `DiscountedUsage` rows keep the normalization the allocator assigned, and `RIFee` rows carry the factor and normalized amount for their reservation's instance type.

**No commitments.** A run with an empty commitment ledger keeps every row `Usage` and is byte-identical to a run produced before commitment simulation existed.

### Split cost allocation (opt-in)

Off by default. Turn it on with `--split-cost-allocation` or with `output.split_cost_allocation: true` in the scenario (`--no-split-cost-allocation` forces it off). It adds **attribution rows without adding cost**: every row described here is an extra line item whose cost and rate columns are all zero, so invoice totals and ground truth are unchanged. FOCUS reports the same split in its own way (see [Split cost allocation charges](#split-cost-allocation-charges)). A run with the flag off writes exactly the rows, values and Parquet bytes it wrote before the feature: the eleven columns were already present as typed nulls, and only their scope metadata changed.

Two host shapes are split, both from the same interval ledger as the rest of CUR:

| Host | What is split | Parent resource |
|---|---|---|
| An EKS node group | Every pod on the group, per vCPU and GB hour | The node group's ARN (`arn:aws:eks:...:nodegroup/...`), whose EC2 `BoxUsage` line items are the rows that bill the nodes |
| An EC2 instance tagged `ecs-cluster` | Every task of an EC2-launch ECS service in that cluster, per vCPU and GB hour | The instance's own `i-…` resource ID |

Each split row is `line_item_line_item_type = Usage` under product code `AmazonEKS` or `AmazonECS`, with a region-prefixed usage type (`EKS-EC2-vCPU-Hours`, `EKS-EC2-GB-Hours`, `ECS-EC2-vCPU-Hours`, `ECS-EC2-GB-Hours`), the pod or task ARN as `line_item_resource_id`, and `line_item_usage_amount` = the split usage. Account, region, Availability Zone, billing period and payer account are copied from the parent host row; the operation is `EKSPod-EC2` for an EKS pod and `ECSTask-EC2` for an ECS task rather than the host's operation. `line_item_line_item_description` reads `$0.00 per EKS split vCPU-hour` (and so on) because the row costs nothing. `resource_tags` / `tags` carry the parent's customer tags merged with the workload's own labels (`aws:eks:namespace`, `aws:eks:workload-name`, `aws:ecs:serviceName`, ...), customer tags with the usual key prefixes. In `resource_tags` the AWS-generated labels are keyed the CUR 2.0 way, in snake case under `aws_` (`aws_eks_namespace`, `aws_ecs_service_name`); in `tags` they keep the `resourceTags/aws:...` form.

The eleven `split_line_item_*` columns report the allocation of the host's own cost: `parent_resource_id`, the reserved and actual usage of the dimension, `split_usage`, `split_usage_ratio`, and the `split_cost` / `unused_cost` pairs on three bases. For a host hour that has rows, `Σ(split_cost + unused_cost)` across them equals that hour's **amortized (effective) cost**, summed over the host's own rows: `line_item_unblended_cost` on `Usage` rows, `reservation_effective_cost` on `DiscountedUsage` rows and `savings_plan_savings_plan_effective_cost` on `SavingsPlanCoveredUsage` rows (a `SavingsPlanNegation` row contributes zero). The `net_` pair (`split_line_item_net_split_cost`, `split_line_item_net_unused_cost`) is the same sum on the net variants (`reservation_net_effective_cost`, `savings_plan_net_savings_plan_effective_cost`), falling back to the gross figure where a row carries no net value, and so it is net of a declared [`discount`](#discounts) as well; without a declared discount both `net_` split columns are null on every row, like every other `*_net_*` column. The `public_on_demand_` pair sums `pricing_public_on_demand_cost`. So a host hour covered by a Reserved Instance or Savings Plan is split at what the coverage actually cost, not at its list price, and its `net_` pair is what the account actually pays for it.

What is deliberately not modelled:

- **The workload inventory is synthesized.** The bundled pricing snapshot has no pod or task inventory, so the pods on a node group and their request sizes are derived deterministically from the scenario seed and the host's resource ID; only their per-hour actual usage moves within the hour. ECS tasks come from each service's own running count, CPU and memory.
- **A node group is one parent row.** Its nodes bill as aggregated `AmazonEC2` `BoxUsage` line items, so `split_line_item_parent_resource_id` is the node-group ARN, never an `i-…` ID, and the group's capacity is the total of the instance types its desired size pays for.
- **Only EC2-hosted ECS capacity is split.** A Fargate service's tasks already bill as their own `AmazonECS` line items, so they get no split rows, matching AWS.
- **The cost basis is amortized, not billed.** The split divides the host hour's effective cost, which for a covered hour is the commitment's amortized cost, while the host's own rows carry their `line_item_unblended_cost` (zero for RI-covered usage, offset by a negation row for Savings Plan coverage). Reconcile the split columns against the effective-basis sum above, not against `line_item_unblended_cost` alone. A [`discount`](#discounts) moves only the `net_` pair: the host's net effective cost is already net of the rate, so the net split follows it while the gross split stays at list minus commitment coverage. `Credit`, `Refund` and `Tax` rows never enter the basis, even when a refund names the resource it reverses: they bill an account-and-product amount, not a host's usage.
- **Unused cost is spread over the workloads.** AWS reports the host's unallocated cost as `unused_cost`; CURGen distributes it across that dimension's rows in proportion to their ratios, so grouping by pod still totals the host's bill.
- **vCPU and memory are weighted 9:1**, roughly as AWS's own split cost data weights the two dimensions, and memory is estimated from the instance type name.
- **A host hour with no workload emits no rows, and is not attributed.** Before a service's first task starts, the host bills but nothing is placed on it, so that hour's cost stays entirely on the host's own line item and a day's split total can fall short of the host's day total by those hours. Every hour that does have rows reconciles exactly.
- **Split rows follow the file's granularity.** They stay hourly under hourly granularity, including `--fidelity aggregated` (a pre-cutoff day keeps its split rows per hour while the host's own rows are one daily row, so under that fidelity reconcile the split columns against the host's rows at the **day** level, not hour by hour). Under `--cur-granularity daily` they roll up to the same UTC day as the host rows, with the day's additive figures summed and `split_line_item_split_usage_ratio` recomputed for the day.

### Restated bill (opt-in)

Off by default. Turn it on with `--restated-bill` or with `output.cur.restated_bill.enabled: true` in the scenario (`--no-restated-bill` forces it off; the CLI flags override only `enabled`). It replays each billing period as several dated versions ("executions") the way AWS rewrites an open bill, in Data Exports' **create new** delivery layout, so a pipeline can be exercised against a period that changes repeatedly before and briefly after it closes.

The other settings are scenario-only (no CLI flags):

| Setting | Default | Range / meaning |
|---|---|---|
| `snapshot_interval_hours` | `24` | `1`–`744`; hours between snapshots from the clamped schedule start `max(period_start, sim_start)` |
| `late_arrival_lag_hours` | `6` | `0`–`8760`; hours a row lags behind its usage end before it becomes visible |
| `service_lag_hours` | `{}` | map of `line_item_product_code` to a lag in hours (`0`–`8760`), overriding `late_arrival_lag_hours` for that product code |
| `post_close_days` | `3` | `0`–`14`; days after the period closes that the final snapshot is taken |

**Schedule.** Snapshot times are derived purely from the simulated calendar, never the wall clock. For each billing period, the schedule starts at `max(period_start, sim_start)`, so no snapshot is written before simulation start. Intra-period snapshots are taken at `clamped_start + k × snapshot_interval_hours`, where `clamped_start = max(period_start, sim_start)`, for `k = 1, 2, ...` while strictly before the period's end; the first snapshot is therefore strictly after the schedule start, and the start instant itself is not emitted. Then a close snapshot is taken at the period's end, then a final snapshot at `period_end + post_close_days`. `period_end` is the end of the calendar month, or simulation end for the last partial period; the close and final snapshots are unchanged. The times are sorted and deduplicated, so a collision (such as `post_close_days: 0` with a snapshot at the close) yields one final snapshot.

**Visibility.** A usage row appears in a non-final snapshot at time `T` when `line_item_usage_end_date + lag(product_code) <= T`, where `lag(product_code)` is the matching `service_lag_hours` entry or `late_arrival_lag_hours`. Daily rows under `--fidelity aggregated` or `--cur-granularity daily` follow the same rule using their daily end. `Purchase` rows — the upfront reservation `Fee`, a monthly Marketplace `Fee` and their discount rows — span more than the charge's hour, so they appear once `line_item_usage_start_date + 1 hour + lag(product_code) <= T`. Period-tail rows — `Credit`, `Refund`, `Tax`, and the AWS Support plan-fee row with its discount row — appear only from the close snapshot onward. Non-final snapshots carry `bill_invoice_id = null`; the final snapshot sets invoice IDs exactly as default output does. The final snapshot is exactly the normal output, row-for-row (the same `identity_line_item_id` values).

**Layout.** When enabled, each snapshot's data and manifest live in their own execution folder, and the top-level manifest is a latest pointer:

```
cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-00001.<codec>.parquet
cur2/metadata/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-Manifest.json
cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json   # latest pointer
```

The execution folder name is the snapshot time in UTC (`YYYYMMDDTHHMMSSZ`) and an `execution_id`, a deterministic short hash of the scenario seed, the billing period and the snapshot index. Each execution manifest carries the default manifest keys — with `dataFiles` full URIs that include the execution folder — plus:

| Field | Meaning |
|---|---|
| `snapshotTime` | The snapshot time, ISO 8601 UTC |
| `final` | Whether this is the final snapshot |
| `invoiced` | Whether the snapshot carries invoice IDs (`false` on non-final snapshots, `true` on the final one) |

Its `executionId` is a UUID derived deterministically from the scenario seed, billing period and snapshot index.

The final version also lives in its own execution folder. The top-level `cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json` is a latest pointer whose `dataFiles` point at the final execution's files and which mirrors the final snapshot manifest, including its `executionId`. There is no bare data file at the default path when enabled. Each snapshot's data is written before its manifest, and the latest pointer is written last.

**Reading.** `cur2_parquet_files` (used by `curgen query` and `read_cur2_table`) decides per billing period. If a period's `cur2/data/BILLING_PERIOD=.../` holds execution folders (the restated layout), the reader uses only the files listed in that period's latest pointer `cur2/metadata/BILLING_PERIOD=.../curgen-cur2-Manifest.json` and never falls back to globbing over the snapshot execution folders; if that latest pointer is missing it raises a clear error naming the period and saying `incomplete restated-bill output; latest manifest missing`. Periods in the default layout keep the previous behavior: the reader uses that period's manifest `dataFiles` when its manifest exists, or globs that period's Parquet files when no manifest exists, so older default-layout runs read exactly as before. `curgen query` and the `cur2` view therefore see only the latest (final) version of a restated period.

**Determinism and scope.** The final snapshot equals the default output row-for-row, and `--jobs 1` and `--jobs N` produce byte-identical output. With the option off, every new branch is gated on `enabled`, so output is byte-identical to a run before the feature and the existing paths, layout and manifest bytes are unchanged. FOCUS output keeps writing once and is unaffected, and ground truth is unchanged.

### AWS Marketplace line items

A scenario's `marketplace_subscriptions` (see [Scenarios](scenarios.md#marketplace_subscriptions)) bill third-party software bought through AWS Marketplace. Their rows differ from AWS's own:

| Column | Marketplace value |
|---|---|
| `bill_billing_entity` | `AWS Marketplace` (every other row is `AWS`) |
| `line_item_legal_entity` | The seller of record, for example `Acme Monitoring, Inc.` |
| `line_item_product_code` | The listing's product code: the scenario's `product_code`, or a stable 25-character code derived from the seller and product name |
| `product_servicecode` | The same product code on hourly usage rows; null on a monthly fee |
| `product` map | Hourly usage carries `product_name` (the listing's title) and `region`; a monthly fee carries only `product_name` |
| `bill_bill_type` | `Anniversary` for hourly usage; `Purchase` for a monthly fee |
| `line_item_line_item_type` | `Usage` for an hourly subscription (one row per active hour); `Fee` for a monthly subscription (one row when it starts, then one at 00:00 UTC on the first of every later month it is active) |
| `line_item_usage_type` | `MP:SoftwareUsage-Hrs` (hourly) or `MP:MonthlySubscription` (monthly) unless the scenario overrides it. These spellings are CURGen's; real listings name their own dimensions |
| `line_item_usage_amount` | `1` for hourly usage; `0` for a monthly fee |
| `pricing_unit` | `Hrs` for hourly usage; `Months` for a monthly fee |
| `pricing_term` | `OnDemand` |
| `line_item_resource_id` | Null |
| `bill_invoice_id` | One invoice per seller for hourly Marketplace usage, and a separate `Purchase` invoice per seller for monthly fees |

A monthly `Fee` row's interval runs from the charge's start to the start of the next calendar month and belongs to its start month's billing period. It bills the fee in `line_item_unblended_cost` and `line_item_blended_cost`, leaves `line_item_unblended_rate`, `line_item_blended_rate`, `line_item_net_unblended_rate`, `pricing_public_on_demand_rate` and `pricing_rate_code` null, and sets `pricing_public_on_demand_cost` to `0`. Its flat region (`product_region_code`), location (`product_location`, `product_location_type`), service code (`product_servicecode`), usage type (`product_usagetype`) and family (`product_product_family`, `product_instance_family`) product columns are null, while the `product` map keeps `product_name`. Hourly Marketplace usage rows keep their hourly interval, rate columns, `product_servicecode`, region/location and `product` map as before; only their invoice ID changes. No Reserved Instance or Savings Plan ever covers a Marketplace row, even when a plan has unused commitment: the rows are never offered to the allocator, so they stay `Usage` or `Fee` at their full price, with every `reservation_*` and `savings_plan_*` column null. Under `--fidelity aggregated`, hourly Marketplace usage rolls up to daily rows like any other `Usage`; `Fee` rows are never merged.

Pinned `type` strings map to pyarrow types as follows (see `src/curgen/schemas.py` module docstring):

| Pinned type | pyarrow type |
|---|---|
| `string` / `String` | `pa.string()` |
| `double` | `pa.float64()` |
| `timestamp` | `pa.timestamp("us")` (no timezone; UTC wall-clock) |
| `Date/Time` | `pa.timestamp("us", tz="UTC")` |
| `timestamp_milliseconds` | `pa.timestamp("ms", tz="UTC")` |
| `Decimal` | `pa.decimal128(20, 10)` |
| `JSON` | `pa.string()` |
| `mapmap<string, string>` | `pa.map_(pa.string(), pa.string())` |
| `mapmap<string, double>` | `pa.map_(pa.string(), pa.float64())` |

`cost_category`, `product`, `resource_tags`, and `tags` are `MAP<string, string>` and round-trip as a true Arrow `map` logical type (not `list<struct<key, value>>`) — this is why the file is written via the record-batch path (`write_batches`) rather than Polars' `sink_parquet`, which has no MAP dtype and would demote them. Schema conformance (column names, types, MAP fidelity) is asserted by `tests/test_schema_conformance.py`.

**Tag map keys.** CUR 2.0 prefixes tag keys by source. `resource_tags` uses `user_` and [normalizes the name](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-migrate.html): an underscore before each uppercase letter, lowercase, any other character an underscore, and no repeated, leading or trailing underscores. So `Environment` is `user_environment`, `CostCenter` and `cost-center` are both `user_cost_center`, and `app.kubernetes.io/name` is `user_app_kubernetes_io_name`. If two keys on a row normalize to the same name, only one value is kept, as in AWS; CURGen keeps the first key in sorted order. The combined `tags` column is not normalized: it keeps `resourceTags/Environment`. Underscore-prefixed simulator tags are filtered out of both. Cost categories appear in `cost_category` under their normalized name with no prefix, and in `tags` as `costCategory/<name>`.

**Derived identifiers and product attributes.** `product_sku` is a stable 16-character identifier of the fields AWS documents (a SKU is `ProductCode + UsageType + Operation`), not AWS's own identifier. `pricing_rate_code` has the form `<product_sku>.<offer term code>.<rate code>`: 16, 10 and 10 characters of `[A-Z0-9]`, starting with the row's `product_sku`. The offer term code is `JRTCKXETXF` for `OnDemand` and a stable 10-character code derived from the term otherwise. The rate code is a stable hash of the rate inputs. `pricing_rate_id` is a stable 12-digit number with no leading zero derived from the same inputs as the rate code. `product_instancesku` and `product_pricing_unit` are null on every row (the unit is in `pricing_unit`), and are out of scope. The other `product_*` columns follow AWS's price list for the row's product and usage. `product_location` is the price list's display name, for example `US East (N. Virginia)`, and is null on data transfer rows, where `product_location_type` is null too; elsewhere `product_location_type` is `AWS Region`, or `AWS Edge Location` on [CloudFront request rows](#cloudfront-edge-geographies). `product_servicecode` is `AWSDataTransfer` on data transfer rows and the product code otherwise; `product_product_family` is the price list's product family, for example `Compute Instance`, `Database Instance`, `Cache Instance`, `Serverless`, `Storage` or `Data Transfer`; and `product_instance_family` is the family's wording, for example `General purpose`, on rows with an instance type. The `product` map holds the price list's legacy attributes for the row as sorted snake_case keys, with empty values omitted and no key repeating a top-level `product_*` column: for example `region`, `product_name`, `operating_system`, `instance_type_family`, `volume_type`, `storage_class`, `transfer_type`, `group`, `vcpu` and `memory`. `product_name` is present on every AWS usage row, where it is the AWS service's name, and so is `region`, except on rows that belong to no region (CloudFront and CloudWatch dashboards); Marketplace rows carry the listing's title instead (see [AWS Marketplace line items](#aws-marketplace-line-items)).

**Resource IDs.** An S3 bucket's resource ID is its bucket name in CUR 2.0, FOCUS, ground truth and tag truth, not an ARN, so all outputs still join.

`line_item_availability_zone` is populated only for zonal products (EC2 including NAT Gateway, EBS, RDS, ElastiCache, OpenSearch and Redshift) and is a real zone of the row's region, derived from the resource ID, so fixed by the seed and spread across the region's zones, or pinned per resource group by the scenario; regional and global products leave it null. Scenario-declared [inter-AZ transfer](scenarios.md#inter-az-data-transfer) rows are `AmazonEC2` `DataTransfer-Regional-Bytes` usage, and `line_item_availability_zone` carries the source zone on the sender row and the destination zone on its receiver row. Scenario-declared [inter-region transfer](scenarios.md#inter-region-data-transfer) rows are `AmazonEC2` too: `USE1-USE2-AWS-Out-Bytes` in the sending region and a free `USE2-USE1-AWS-In-Bytes` in the receiving one, each in its own resource's zone, with an empty `line_item_operation`. The instance fields (`product_instance_type`, `product_instance_family`) are populated only where the product has an instance type.

### Data transfer endpoints

`product_from_location`, `product_from_location_type`, `product_from_region_code` and the matching three `product_to_*` columns are filled on data transfer rows only, and are null everywhere else:

| Row | From: location, type, region code | To: location, type, region code |
|---|---|---|
| S3 internet transfer | `US East (N. Virginia)`, `AWS Region`, `us-east-1` | `External`, `Other`, null |
| CloudFront internet transfer | `United States`, `AWS Edge Location`, null | `External`, `Other`, null |
| Inter-region transfer | `US East (N. Virginia)`, `AWS Region`, `us-east-1` | `US East (Ohio)`, `AWS Region`, `us-east-2` |
| Inter-AZ transfer | `us-east-1a`, `AWS Availability Zone`, `us-east-1` | `us-east-1b`, `AWS Availability Zone`, `us-east-1` |

The internet and inter-region values are the AWS price list's for the same usage type. CloudFront starts at the edge geography in the usage type's prefix (`EU-DataTransfer-Out-Bytes` is `Europe`), whatever region the distribution's account uses, and a geography has no region code. A discount row carries the endpoints of the charge it discounts.

An inter-AZ row names the two zones, source first. An inter-region row puts the billed region in `product_from_*` on both the outbound and the inbound row, as the price list does; its `product` map adds `transfer_type` (`InterRegion Outbound` or `InterRegion Inbound`). FOCUS carries the inter-region values in `SkuPriceDetails` as `x_TransferType`, `x_FromRegionCode` and `x_ToRegionCode`.

### CloudFront edge geographies

CloudFront bills by where viewers are served, so its rows name the edge geography in the usage type's prefix and not the region of the distribution's account. The CUR 2.0 values are the AWS price list's:

| Column | Requests (`EU-Requests-Tier2-HTTPS`) | Data transfer (`EU-DataTransfer-Out-Bytes`) |
|---|---|---|
| `product_location`, `product_location_type` | `Europe`, `AWS Edge Location` | null; see [Data transfer endpoints](#data-transfer-endpoints) |
| `product['transfer_type']` | absent | `CloudFront Outbound` |
| `product_region_code`, `product['region']` | null, absent | null, absent |

FOCUS has the same geography in `RegionName`, but its `RegionId` is not null. AWS's FOCUS export gives each geography one region code, as the FinOps Foundation's [sample of it](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data) shows, and CURGen uses the same codes:

| Prefix | Geography (`RegionName`) | `RegionId` |
|---|---|---|
| `AP` | `Asia Pacific` | `ap-southeast-1` |
| `AU` | `Australia` | `ap-southeast-2` |
| `CA` | `Canada` | `ca-central-1` |
| `EU` | `Europe` | `eu-west-1` |
| `IN` | `India` | `ap-south-1` |
| `JP` | `Japan` | `ap-northeast-1` |
| `ME` | `Middle East` | `me-south-1` |
| `SA` | `South America` | `sa-east-1` |
| `US` | `United States` | `us-east-1` |
| `ZA` | `South Africa` | `af-south-1` |

To leave CloudFront out of a FOCUS report by region, group by `RegionName`, or filter on `ServiceName`.

### Cost categories

A scenario's [`cost_categories`](scenarios.md#cost_categories) label every CUR 2.0 line item: usage, commitment, Marketplace, discount, credit, refund, tax, Support and split cost rows, hourly or daily, and in every version of a restated bill. Each category that has a value for the row appears twice:

- **`cost_category`** has the name normalized as `resource_tags` keys are, with no prefix: `Cost Center` is `cost_center`. When two names normalize to one key only one value is kept, as in AWS; CURGen keeps the category declared first.
- **`tags`** keeps the name as declared, after the resource tags: `costCategory/Cost Center`.

A category with no value for the row has no entry in either. Rules see the row as written, so a tag that a `tagging_policy` hides or respells does not match, and a row that carries no resource tags, such as `SavingsPlanNegation`, a fee, a credit or a tax row, matches no tag rule and takes the category's default.

Categories are labels. They change no cost, row count or other column, and they are not in FOCUS or ground truth: the declared rules and the row's own columns fully determine them.

### Bedrock callers

`line_item_iam_principal` holds the ARN of the IAM principal that called the model, on the `AmazonBedrock` rows of an endpoint whose scenario sets `iam_principal`. AWS fills this column only when the export includes IAM principal data; declaring a caller stands for turning that on. It is null on every other row, including the tax row for Bedrock.

A caller that changes mid-run changes on the row for that hour. A daily rollup never merges two callers: a day with a change has one row per caller. The caller sets no price, and FOCUS has no column for it.

### Credit, refund and tax line items

A scenario's `credits`, `refunds` and `tax` (see [Scenarios](scenarios.md#credits)) add three more `line_item_line_item_type` values, written after the billing period's usage, commitment and Marketplace rows:

| Type | `line_item_tax_type` | `bill_bill_type` | Charge period | `line_item_usage_amount` | `line_item_unblended_cost` |
|---|---|---|---|---|---|
| `Credit` | null | `Anniversary` | The billing period clipped to the run | `0` | Negative: the credit applied to that account and product code in the period |
| `Refund` | null | `Refund` | The whole calendar billing period, start to exclusive end | `0` | Negative: the refunded amount |
| `Tax` | The declared tax type (`VAT`, `USSalesTax`, `GST`, ...) | `Anniversary` | The whole calendar billing period, start to exclusive end | `1` | Positive: `rate` times the period's net base |

`line_item_unblended_cost` and `line_item_blended_cost` hold the same signed amount, with `line_item_usage_amount` `1` only on tax rows. A credit's `line_item_unblended_rate` and `line_item_blended_rate` are the same negative amount as formatted text; a refund and a tax row leave those rate columns null. Without a declared discount every `*_net_*` column on the row is null; with one, `line_item_net_unblended_cost` holds the same signed amount, a credit's `line_item_net_unblended_rate` matches its rate, and refund and tax rows still leave the net rate null. `pricing_public_on_demand_cost` is `0` on every adjustment row and `pricing_public_on_demand_rate` is null: nothing was consumed at list price. `pricing_rate_code` and `pricing_rate_id` are null on every adjustment row. `pricing_term` is `OnDemand` on credit and refund rows and null on tax rows; `pricing_unit` is null on all three. `pricing_currency` is `USD` on credit and refund rows and null on tax rows.

`line_item_line_item_description` is the credit or refund name, or `Tax for product code <line_item_product_code>` for tax. `line_item_product_code` is the product code the adjustment belongs to, and `bill_billing_entity` matches the entity taxed, so a tax row on Marketplace charges keeps the listing's seller as `line_item_legal_entity`. A credit or refund keeps its product columns as before, with `product_servicecode` equal to the product code; a tax row leaves every flat `product_*` column null, and its `product` map holds only `product_name` (the product's service name, or the listing's title on Marketplace). No adjustment row carries a `line_item_resource_id`: a refund's declared `resource_id` is still validated and still recorded in FOCUS and ground truth, but CUR has no resource on the row. A refund bills under the `Refund` invoice; a tax row on Marketplace charges bills under that seller's Marketplace invoice; credits and AWS tax rows bill under the plain monthly AWS invoice (see [Billing periods](#billing-periods)).

Adjustment rows hash their own charge identity and share the period's occurrence state with the usage rows, so duplicate identities are numbered continuously across every row of the period. Several tax entries on the same `(account, product code, billing entity)` each get their own row, told apart by `line_item_tax_type`; the tax type is part of the charge identity, so their `identity_line_item_id` values stay unique within the interval.

Credits are applied to *credit-eligible* charges only: AWS-entity usage and recurring-fee rows. Upfront fees and every Marketplace row are ineligible, and two credits never use the same charge. Tax is computed per `(account, product code, billing entity)` on the period's charges after credits and refunds; a key whose net base is zero or negative gets no tax row, and several tax entries tax the same base independently.

Both bases are the charge **after** a declared [`discount`](scenarios.md#discount), identically in CUR 2.0, FOCUS and ground truth. In CUR 2.0 that means the period's `EdpDiscount` / `PrivateRateDiscount` line items are part of the base, so a credit or tax row is computed from gross minus discount; the one exception is the discount on an upfront `Fee` / `SavingsPlanUpfrontFee`, which lowers the tax base but never the credit-eligible amount, because a fee was never eligible. Adjustment rows are never discounted themselves: their `discount` map is empty and `discount_total_discount` is null. Without a declared discount every `*_net_*` column on them is null (the general rule); with one, they behave as before and `line_item_net_unblended_cost` equals `line_item_unblended_cost`.

### AWS Support line items

A scenario's [`support`](scenarios.md#support) block bills an AWS Support plan fee. It is off by default: no block, or `plan: none`, bills nothing.

One `Usage` row is written per billing period, billed to the plan's `billing_account` (the payer by default) and rendered after that period's usage, commitment, Marketplace and adjustment rows:

| Column | Support value |
|---|---|
| `line_item_product_code`, `product_servicecode` | `AWSSupportDeveloper`, `AWSSupportBusiness` or `AWSSupportEnterprise` |
| `line_item_usage_type` | `Dollar` |
| `line_item_operation`, `product_operation` | Null |
| `line_item_line_item_description` | `AWS Support (Developer)`, `AWS Support (Business)`, `AWS Support (Enterprise)` or `AWS Enterprise On Ramp` |
| `line_item_usage_amount` | `1` |
| `pricing_unit` | `Dollar` |
| `line_item_unblended_cost`, `line_item_unblended_rate`, `pricing_public_on_demand_cost` | The period's plan fee |
| `product_product_family` | `Support` |
| `bill_invoice_id` | The plain monthly AWS invoice |

The row carries no `line_item_resource_id`. The charge period spans the whole calendar billing period, start to `23:59:59` on its last day (one second before the period's exclusive end), even when the run covers only part of the month; `bill_billing_period_start_date` / `_end_date` are the full calendar month, as on every other row of the period. No new columns: the pinned schema is unchanged. Without a declared discount its `*_net_*` columns are null, as on every row.

The fee is the greater of the plan's monthly minimum and its marginal tiered percentage of the period's **gross** AWS charges. The schedules are AWS's legacy 2026 list prices; `SUPPORT_SCHEDULES` in `src/curgen/support.py` is their source of truth.

| Plan | Product code | Basis | Minimum | Marginal rates |
|---|---|---|---|---|
| `developer` | `AWSSupportDeveloper` | Per account | $29 | 3% of all charges |
| `business` | `AWSSupportBusiness` | Per account | $100 | 10% to $10K, 7% to $80K, 5% to $250K, 3% above |
| `enterprise_on_ramp` | `AWSSupportEnterprise` | Payer family | $5,500 | 10% of all charges |
| `enterprise` | `AWSSupportEnterprise` | Payer family | $15,000 | 10% to $150K, 7% to $500K, 5% to $1M, 3% above |

The base is the period's gross charges before the scenario [`discount`](#discounts) and before credits. It always excludes support itself, so the fee cannot compound; excludes Marketplace unless `include_marketplace: true`; and is net of credits only when `include_credits: true`, never below zero. Developer and Business use the billing account's own charges, while Enterprise On-Ramp and Enterprise aggregate every account under the same payer and bill the one charge to the billing account. The fee is a **monthly** figure and is not prorated, even when the run covers only part of the month.

A declared discount nets the support line like any other charge: gross `line_item_unblended_cost` stays the plan fee, every `*_net_*` column is scaled by `1 - rate`, `discount_total_discount` and the `discount` map are filled, and one negative `EdpDiscount` / `PrivateRateDiscount` row follows it with the same charge period. The fee base itself stays gross, so the discount never moves which tier the fee lands in.

Support rows are outside the [credit, refund and tax](#credit-refund-and-tax-line-items) bases: a credit never pays for a support fee and a tax entry never taxes one. Hourly ground-truth checkpoints exclude the charge as well; its `support_charge` record (§2) is the answer key. FOCUS renders the same fee as one `Usage` row per billing period (see [AWS Support charges](#aws-support-charges)); on a FOCUS run with a support plan, `SUM(BilledCost)` and `SUM(ListCost)` include it and equal CUR 2.0's totals.

### Write Settings

From `src/curgen/parquet_writer.py` (`DEFAULT_COMPRESSION`, `DEFAULT_ZSTD_LEVEL`, `DEFAULT_ROW_GROUP_SIZE`):

- **Compression:** zstd, level 7 by default (benchmark-chosen; the pyarrow/library default is level 3). The codec is configurable via `output.cur.compression` for CUR 2.0 and, separately, `output.focus.compression` for [FOCUS](#1b-focus-v12-v14-v15-opt-in-focus); zstd-7 remains the default for both, and codecs that do not support a level are written without one
- **Row group size:** 262,144 rows
- **Dictionary encoding:** every string-typed top-level column by default (not a curated subset) — pyarrow falls back to plain encoding per chunk if a dictionary would exceed the page-size limit, so near-unique columns aren't pessimized

### Product Codes (`line_item_product_code`)

| Service | ProductCode |
|---------|-------------|
| EC2 | `AmazonEC2` |
| EBS | `AmazonEC2` (usage types `EBS:...`, product family `Storage`) |
| ELB | `AWSELB` |
| Lambda | `AWSLambda` |
| DynamoDB | `AmazonDynamoDB` |
| EKS | `AmazonEKS` |
| ECS | `AmazonECS` |
| ElastiCache | `AmazonElastiCache` |
| Redshift | `AmazonRedshift` |
| OpenSearch | `AmazonES` |
| RDS | `AmazonRDS` |
| S3 | `AmazonS3` |
| SQS | `AWSQueueService` |
| SNS | `AmazonSNS` |
| NAT Gateway | `AmazonEC2` (usage type `NatGateway-Hours`) |
| CloudFront | `AmazonCloudFront` |
| CloudWatch and CloudWatch Logs | `AmazonCloudWatch` |
| KMS | `awskms` |
| API Gateway | `AmazonApiGateway` |
| Secrets Manager | `AWSSecretsManager` |
| Bedrock | `AmazonBedrock` |
| SageMaker endpoint, notebook instance, job | `AmazonSageMaker` |
| Athena | `AmazonAthena` |
| Glue | `AWSGlue` |
| Public IPv4 address, interface endpoint, Transit Gateway attachment | `AmazonVPC` |
| AWS Support (Developer) | `AWSSupportDeveloper` (usage type `Dollar`) |
| AWS Support (Business) | `AWSSupportBusiness` (usage type `Dollar`) |
| AWS Support (Enterprise / Enterprise On-Ramp) | `AWSSupportEnterprise` (usage type `Dollar`) |

Source: `product_code=` assignments in `src/curgen/expansion.py`. AWS Marketplace rows carry the listing's own product code instead (see [AWS Marketplace line items](#aws-marketplace-line-items)), and the three AWS Support codes come from `SUPPORT_SCHEDULES` in `src/curgen/support.py` rather than `expansion.py`.

EBS is not an AWS product code. AWS bills EBS storage, provisioned IOPS and provisioned throughput under `AmazonEC2`, and CURGen does the same, so a `line_item_product_code` rollup shows a single EC2 figure. Those rows keep product family `Storage`, while EC2 instance rows are `Compute Instance`.

### Usage Type Examples (`line_item_usage_type`)
- EC2: `BoxUsage:m5.large` / `SpotUsage:m5.large`; the operation is the platform code
  (`RunInstances`, `RunInstances:0002` Windows, `RunInstances:0010` RHEL, `RunInstances:000g`
  SUSE), with an approximate `:SVnnn` suffix on Spot. A capacity reservation adds
  `Reservation:m5.large` and `UnusedBox:m5.large`
- EBS: `EBS:VolumeUsage.gp3` / `EBS:VolumeP-IOPS.gp3` / `EBS:VolumeP-Throughput.gp3`
  (io1 is `piops`; gp2, st1 and sc1 bill neither IOPS nor throughput, so no such rows); the
  operation is `CreateVolume-Gp2`, `-Gp3`, `-Io1`, `-Io2`, `-St1` or `-Sc1`, and bare
  `CreateVolume` for standard
- ELB: `LoadBalancerUsage` / `LCUUsage`; every load balancer kind uses `LCUUsage` and the
  operation tells them apart (`LoadBalancing:Application`, `LoadBalancing:Network`,
  `LoadBalancing:Gateway`, classic `LoadBalancing`)
- Lambda: `Lambda-GB-Second` / `Request`; the duration unit is `Lambda-GB-Second`
- DynamoDB: `ReadCapacityUnit-Hrs` / `WriteCapacityUnit-Hrs` (provisioned, operation
  `CommittedThroughput`), `ReadRequestUnits` / `WriteRequestUnits` (on-demand, operation
  `PayPerRequestThroughput`), `TimedStorage-ByteHrs` (storage, unit `GB-Mo`, operation
  `StandardStorage`). A `STANDARD_IA` table has `IA-` before each of them, after any region
  prefix (`IA-ReadCapacityUnit-Hrs`, `EU-IA-TimedStorage-ByteHrs`), with the same units and
  operations. Its `product` map has `group` `DDB-ReadUnitsIA` or `DDB-WriteUnitsIA` on capacity
  and requests, and `volume_type` `Amazon DynamoDB - Indexed DataStore - IA` on storage.
  In FOCUS, its rows have their own `SkuId` and `x_TableClass` `STANDARD_IA` in
  `SkuPriceDetails`; a Standard table's rows have no `x_TableClass`
- NAT Gateway: `NatGateway-Hours` / `NatGateway-Bytes`
- Public IPv4 addresses: `PublicIPv4:InUseAddress` (operation `AssociateAddressVPC`) /
  `PublicIPv4:IdleAddress` (operation `AllocateAddressVPC`), unit `Hrs`
- Interface endpoints: `VpcEndpoint-Hours` (unit `Hrs`, quantity = Availability Zones) /
  `VpcEndpoint-Bytes` (unit `GB`), operation `VpcEndpoint`
- Transit Gateway: `TransitGateway-Hours` (unit `hour`) / `TransitGateway-Bytes` (unit
  `GigaBytes`), operation `TransitGatewayVPC`. The rows belong to the attachment, in the account of
  the attached VPC; the Transit Gateway itself has no row
- Data transfer: `DataTransfer-Regional-Bytes` between Availability Zones;
  `USE1-USE2-AWS-Out-Bytes` / `USE2-USE1-AWS-In-Bytes` between regions, which always name both
  regions, the billed one first, and spell us-east-1 as `USE1`; `product_servicecode` is
  `AWSDataTransfer`
- S3: `TimedStorage-ByteHrs` (storage; each class has its own base name, for example
  `TimedStorage-SIA-ByteHrs`, and the `product` map carries `storage_class`; see
  [S3 usage types](#s3-usage-types) for the rest),
  `Requests-Tier1` / `Requests-Tier2` (requests), `DataTransfer-Out-Bytes` (transfer); the
  resource ID is the bucket name, not an ARN
- CloudFront: `US-Requests-Tier2-HTTPS` / `US-DataTransfer-Out-Bytes` (the prefix is the
  edge geography whose rates apply, such as `US-` or `EU-`, not an AWS region code; both rows
  use `line_item_operation = "GET"` and [name that geography](#cloudfront-edge-geographies))
- KMS: product code `awskms`; `KMS-Keys` (unit `Keys`) / `KMS-Requests` /
  `KMS-Requests-Asymmetric`
- Secrets Manager: `AWSSecretsManager-Secrets` (unit `Secrets`) /
  `AWSSecretsManagerAPIRequest` (unit `API Requests`)
- Athena: `DataScannedInTB` (unit `Terabytes`) / `ReservedCapacityInDPUHours` (unit `DPU-Hour`), both
  with a blank operation, as in AWS's price list
- Glue: `ETL-DPU-Hour` (operation `Jobrun`), `ETL-Flex-DPU-Hour` (`FlexJobrun`) and `Crawler-DPU-Hour`
  (`CrawlerRun`), all in `DPU-Hour` / `Catalog-Storage` (unit `Obj-Month`) / `Catalog-Request` (unit
  `Request`)
- CloudWatch Logs: `DataProcessing-Bytes` / `TimedStorage-ByteHrs`
- CloudWatch metrics: `CW:MetricMonitorUsage` (unit `Metrics`, operation `MetricStorage`),
  `CW:Requests` (unit `Requests`, operation `PutMetricData`) and `CW:GMD-Metrics` (unit `Metrics`,
  operation `GetMetricData`). AWS charges these to an account and region, so the rows have no
  resource ID and no tags. Ground truth says which metric group each charge came from.
  `MetricStorage` and `PutMetricData` are CURGen's choice, because AWS's price list leaves those
  operations blank
- CloudWatch alarms: `CW:AlarmMonitorUsage`, `CW:HighResAlarmMonitorUsage` and
  `CW:CompositeAlarmMonitorUsage` (unit `Alarms`). A standard or high-resolution alarm's usage
  counts the metrics it evaluates, a composite alarm's is one alarm. Their operation, `Unknown`, is
  also CURGen's choice
- CloudWatch dashboards: `DashboardsUsageHour`, or `DashboardsUsageHour-Basic` for up to 50
  metrics (unit `Dashboards`, operation `DashboardHour`). A dashboard belongs to no region, so the
  usage type has no prefix and `product_region_code` is null
- API Gateway: `ApiGatewayRequest` (REST, operation `ApiGatewayRequest`),
  `ApiGatewayHttpRequest` (HTTP API, operation `ApiGatewayHttpApi`), `ApiGatewayMessage` /
  `ApiGatewayMinute` (WebSocket, operation `ApiGatewayWebSocket`)
- ElastiCache: `NodeUsage:cache.r6g.xlarge`; the operation is `CreateCacheCluster:0001`
  (Memcached), `CreateCacheCluster:0002` (Redis) or `CreateCacheCluster:Valkey` (Valkey)
- Redshift: `Node:ra3.16xlarge`; the operation is `RunComputeNode:0001`
- EKS control plane: `AmazonEKS-Hours:perCluster` (operation `CreateOperation`, unit `Hours`);
  a cluster on extended support adds `AmazonEKS-Hours:extendedSupport` (operation
  `ExtendedSupport`, unit `Hours`); EKS node groups are `AmazonEC2` `BoxUsage:<type>`
- RDS: `InstanceUsage:<class>` (single-AZ) / `Multi-AZUsage:<class>` (Multi-AZ), where the
  class spells `xlarge` as `xl` (for example `InstanceUsage:db.r6g.2xl`) except the families
  m1, m2, m3, m4, r3, r4, t2, t4g and x2g and the class `db.x1e.xlarge`. An instance hour's
  operation is `CreateDBInstance:NNNN` per engine: mysql `0002`, postgres `0014`, mariadb
  `0018`, aurora-mysql `0016`, aurora-postgresql `0021`, SQL Server Express/Web/Standard/Enterprise
  `0010`/`0011`/`0012`/`0015`, Oracle SE2 license-included/BYOL `0020`/`0019`, Oracle EE BYOL
  `0005`, Db2 SE/AE BYOL `0028`/`0029`, and bare `CreateDBInstance` for an unknown engine and
  for storage and IOPS rows. Storage and IOPS usage types are `RDS:GP3-Storage` /
  `RDS:PIOPS-Storage` (io1) and `RDS:GP3-PIOPS` / `RDS:PIOPS` (io1);
  `RDS:ChargedBackupUsage` has operation `Not Applicable`. RDS Extended Support adds
  `ExtendedSupport:Yr1-Yr2:MySQL5.7` or `ExtendedSupport:Yr3:PostgreSQL11`. Multi-AZ storage
  and IOPS types carry a `Multi-AZ` infix (`RDS:Multi-AZ-GP3-Storage`,
  `RDS:Multi-AZ-GP3-PIOPS`, ...); gp2 bills no IOPS type in either mode.
- Aurora instances: `InstanceUsage:<class>` / `InstanceUsageIOOptimized:<class>`, or
  `Aurora:ServerlessV2Usage` / `Aurora:ServerlessV2IOOptimizedUsage` for Serverless v2
- Aurora clusters: `Aurora:StorageUsage` / `Aurora:IO-OptimizedStorageUsage`,
  `Aurora:StorageIOUsage` (Aurora Standard only) and `Aurora:BackupUsage`
- OpenSearch: `ESInstance:<type>` (data and dedicated-master nodes alike; the usage type drops
  the instance type's trailing `.search`, so `ESInstance:r6g.2xlarge` while
  `product_instance_type` keeps `r6g.2xlarge.search`), `ES:GP3-Storage` / `ES:GP2-Storage`;
  operation `ESDomain`
- ECS Fargate: `Fargate-vCPU-Hours:perCPU` / `Fargate-GB-Hours`, both unit `hours` and
  operation `FargateTask`; EC2-launch-type services emit no ECS row (AWS bills only the
  instances)
- Split cost rows: operation `EKSPod-EC2` for EKS pods and `ECSTask-EC2` for ECS tasks
- SQS: `Requests-RBP` / `Requests-FIFO-RBP` in us-east-1, `<prefix>-Requests-Tier1` /
  `<prefix>-Requests-FIFO-Tier1` elsewhere
- SNS: `Requests-Tier1` / `F-Request-Tier1`

**Units.** `pricing_unit` uses AWS's names: KMS keys `Keys` (monthly rate, quantity = keys / 730
per hour), Secrets Manager secrets `Secrets` (monthly rate, prorated by 1/730 per hour) and API
requests `API Requests`, DynamoDB storage `GB-Mo` (monthly rate, prorated by 1/730 per hour),
Lambda duration `Lambda-GB-Second`, Fargate `hours`, and EKS cluster and extended support
`Hours`. Every row still satisfies `line_item_unblended_cost = line_item_usage_amount *
line_item_unblended_rate`; switching a row to a monthly unit prorates its quantity and
multiplies its rate by 730, so costs are unchanged.

Extended support is never inferred from version end-of-support dates: a scenario turns it on
explicitly with the `extended_support` event field, and for RDS also picks the pricing year with
`extended_support_tier` (`yr1_yr2` or `yr3`). RDS bills the surcharge per vCPU-hour, so a larger
instance pays more and a Multi-AZ deployment doubles the quantity to cover its standby. EKS adds
its surcharge on top of the standard cluster hour rather than replacing it. Both are additive:
the standard `InstanceUsage:<class>` / `Multi-AZUsage:<class>` and
`AmazonEKS-Hours:perCluster` rows keep billing.

These base names match AWS's offer spelling. Outside us-east-1 the emitted type is
prefixed with the region code (`USW2-BoxUsage:m5.large`, `EU-Requests-Tier1`,
`APS1-NatGateway-Hours`); us-east-1 is unprefixed. Some services differ: API Gateway, Athena, Glue,
Secrets Manager, EKS, Fargate, SageMaker and Amazon VPC also prefix us-east-1 (`USE1-...`, for example
`USE1-AmazonEKS-Hours:perCluster` and `USE1-Fargate-GB-Hours`), KMS uses the full region name
(`us-east-1-KMS-Keys`), Bedrock usage types already carry the exporter's prefix, and
CloudFront uses the edge geography its region maps to (`US-DataTransfer-Out-Bytes`,
`EU-Requests-Tier2-HTTPS`). What is still different
from AWS is listed in [Limitations](limitations.md).

### Reading CUR 2.0 Output

The bundled CLI is the intended way to query a run without loading it into pandas or Athena:

```bash
curgen query <run_output_dir> "SELECT line_item_product_code, SUM(line_item_unblended_cost) FROM cur2 GROUP BY 1"
```

This registers every `cur2/data/**/*.parquet` file as one DuckDB view named `cur2` (and, when the run wrote FOCUS output — see §1b — a `focus` view over the highest version written, plus a versioned view such as `focus_v1_5` for each file present). Raw pyarrow also works directly:

```python
import pyarrow.parquet as pq

month = "cur2/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet"  # the default codec
table = pq.read_table(month, partitioning=None)
table = pq.read_table(
    "cur2/data",
    partitioning=None,
    filters=[("line_item_product_code", "=", "AmazonEC2")],
    columns=["line_item_resource_id", "line_item_unblended_cost"],
)
df = table.to_pandas()
```

---

## 1b. FOCUS v1.2 / v1.4 / v1.5 (opt-in: `--focus`)

CURGen also renders FOCUS through `FocusObserver` (`src/curgen/observers/focus.py`). It is a supported, opt-in output. Three spec versions are available, **1.2**, **1.4** and **1.5**, and **1.5 is the default**. Each has its own pinned schema under `schemas/focus_v1_*_columns.json`, built by `curgen.schemas.focus_schema(version)` and listed in `curgen.schemas.SUPPORTED_FOCUS_VERSIONS`. Every pinned column is present in the Parquet file; the columns for features CURGen does not model are present-but-null. The [schema reference](reference/schema.md) lists every column and whether it is populated; [Known gaps](#known-gaps) explains why each null column is null.

| Version | Columns | In scope | Present-but-null | Data file | Manifest |
|---|---|---|---|---|---|
| 1.2 | 60 | 59 | 1 | `curgen-focus-v1_2.<codec>.parquet` | `curgen-focus-Manifest-v1_2.json` |
| 1.4 | 65 | 62 | 3 | `curgen-focus-v1_4.<codec>.parquet` | `curgen-focus-Manifest-v1_4.json` |
| 1.5 | 69 | 63 | 6 | `curgen-focus-v1_5.<codec>.parquet` | `curgen-focus-Manifest-v1_5.json` |

v1.5 is v1.4 plus four `Conditional` columns: `AllocatedServiceName`, which CURGen fills when [split cost allocation](#split-cost-allocation-charges) is on, and `CredentialId`, `PrincipalId` and `RequesterDetails`, which it never populates. There is no official changelog for the 1.5 column list yet, so the delta was established by diffing the published v1.4 and v1.5 column lists. v1.2 is the version AWS exports, so CURGen writes AWS's table for it; the rest of this section describes v1.4 and v1.5, and [FOCUS 1.2: the AWS export table](#focus-12-the-aws-export-table) says where v1.2 differs.

Like `CUR2Observer`, it is ledger-driven: rendering happens once, in `finalize()`, one calendar month at a time. Within a month it expands one window of hours at a time and streams Arrow chunks to that month's file, so no step holds the whole run's rows in memory. Under the daily granularity it steps day-aligned windows and rolls each window up before rendering the next, so a UTC day is never split and at most one window of hourly rows is resident. That ledger expansion and any commitment allocation happen **once per period, however many versions are requested**. Each rendered chunk is then projected into every requested version: one more Arrow table build and one more file write per version, but no second pass over the ledger.

It is **off by default**. Turn it on with `curgen run --focus` or with `output.focus_enabled: true` in the scenario; `--no-focus` forces it off. Choose versions with the repeatable `--focus-version VERSION` flag or with `output.focus_versions` (a list; default `["1.5"]`, canonical order oldest first). `--focus-version` implies `--focus`, and an explicit `--no-focus` still wins. `--focus-version 1.4 --focus-version 1.5` writes both files, plus both manifests, in every month's partition. Choose row granularity with `--focus-granularity {hourly,daily}` or `output.focus_granularity` (default `hourly`); it also implies `--focus`, and `--no-focus` still wins. It renders from the same interval ledger as CUR 2.0, so:

- **CUR is unaffected.** Turning FOCUS on never changes a CUR byte.
- **Costs agree.** FOCUS renders from the same ledger as CUR 2.0, and each cost basis (`BilledCost`, `EffectiveCost`, `ListCost`) reconciles to the corresponding CUR total over a billing period (see Commitment charges).
- **Billing periods agree.** `BillingPeriodStart` / `BillingPeriodEnd` are the calendar month of the CUR row, and `InvoiceId` is the same invoice ID as the matching CUR row's `bill_invoice_id` (§Billing periods).

One difference from CUR remains:

- **Granularity is independent.** FOCUS ignores `--fidelity` / `output.cur.aggregation_enabled`. With the default `hourly` granularity every usage row is one hour. With `daily`, every row whose charge period is one hour is rolled up to its UTC day, including commitment-covered, unused-commitment, hourly recurring-fee and hourly Marketplace rows; rows that are already one-off or longer than an hour pass through unchanged, and a one-time purchase stays one row. Daily totals equal the hourly totals exactly; only the row shape changes.

### Spot pricing

EC2 Spot usage rows carry `PricingCategory="Dynamic"`. `ListUnitPrice` and `ListCost` are at the public On-Demand price, the same figures CUR 2.0 reports in `pricing_public_on_demand_rate` and `pricing_public_on_demand_cost`. `ContractedUnitPrice`, `ContractedCost`, `BilledCost` and `EffectiveCost` are at the Spot rate. The `PricingCurrency*` twins match. `SkuPriceId` follows the Spot rate. Spot rows are never covered by a commitment, so their seven `CommitmentDiscount*` columns stay null. A declared discount still nets the billed, contracted and effective figures and leaves the list price alone.

### Capacity reservations

`CapacityReservationId` is the reservation's ARN and `CapacityReservationStatus` is `Used` on an instance that fills it or `Unused` on the capacity nobody uses, whose `ResourceId` is the reservation. Both are null elsewhere. FOCUS has no value for a whole reservation, so CUR 2.0's zero-cost `Reserved` row has no FOCUS row. A commitment that covers either row sets the `CommitmentDiscount*` columns as usual: a row can be `Unused` capacity and `Used` commitment at once.

### AI token rows

Amazon Bedrock token charges follow FOCUS 1.5 AI model billing. Four `SkuMeter` values identify the token kind: `Input Tokens`, `Output Tokens`, `Cache Read Input Tokens` and `Cache Write Input Tokens`.

| Column | Bedrock token row |
|---|---|
| `ConsumedUnit`, `ConsumedQuantity` | `Tokens`, and the raw token count |
| `PricingUnit`, `PricingQuantity` | `1000000 Tokens`, and tokens divided by 1,000,000 |
| `ListUnitPrice`, `ContractedUnitPrice`, `PricingCurrency*UnitPrice` | USD per 1,000,000 tokens |

The block rate is computed in `Decimal` before any ten-decimal rounding or float conversion, so an exact list price such as `$0.00875` per million tokens is not rounded to `$0.0088`. Costs are unchanged: `PricingQuantity * unit price` equals the token cost, and `ConsumedQuantity == PricingQuantity * 1000000`.

`SkuPriceDetails` carries both the existing `x_Provider`, `x_Model`, `x_Tier`, `x_Region` and `x_Meter` keys and the FOCUS-defined model properties:

| Property | Value on a token row |
|---|---|
| `TokenDirection` | `Input` on input, cache read and cache write rows; `Output` on output rows |
| `TokenCacheAction` | `Read` on cache read and `Write` on cache write; on the input row `Uncached` only when the model/tier/region prices both cache reads and cache writes separately, otherwise omitted; never on output rows |
| `ModelDeveloper` | The provider |
| `ModelId` | The model name as billed |
| `ModelFamily`, `ModelVersion` | From a curated model table. Models with no distinct version (for example `Nova Micro`, `Command R`, `gpt-oss-*`) omit `ModelVersion`; unknown models omit both |

FOCUS 1.4 does not define these six properties and requires non-FOCUS keys to start with `x_`, so v1.4 files omit them while v1.5 files carry them; every other shared column is identical between the two versions. `ServiceSubcategory` for `AmazonBedrock` is `Generative AI` under `AI and Machine Learning`.

`hourly_input_tokens` counts input tokens that were neither read from nor written to the prompt cache (AWS's `inputTokens`), so uncached input, cache reads and cache writes never double-count a token. Cache tokens with no published price for that model, tier and region emit no row; the run records a pricing fallback (which `--strict` rejects) instead of dropping them silently.

### Commitment charges

A commitment-aware run renders up to four row shapes from the same ledger CUR uses:

| Shape | Identifying fields | Costs |
|---|---|---|
| Uncovered usage | `ChargeCategory="Usage"`, `PricingCategory="Standard"` | Public On-Demand |
| Covered usage | `ChargeCategory="Usage"`, `PricingCategory="Committed"`, `CommitmentDiscountStatus="Used"` | `BilledCost=0`; `EffectiveCost` from the commitment allocator; `ListCost` is still the public On-Demand cost |
| Unused commitment | `ChargeCategory="Usage"`, `PricingCategory="Committed"`, `CommitmentDiscountStatus="Unused"` | `BilledCost=0`, `ListCost=0`; `EffectiveCost` is the amortized unused fee |
| Purchase | `ChargeCategory="Purchase"`, `ChargeFrequency="One-Time"` or `"Recurring"` | Carries the cash fee; `EffectiveCost=0` |

`CommitmentDiscountCategory` is `Usage` for a Reserved Instance and `Spend` for a Savings Plan, so the covered and unused rows stay distinguishable. `CommitmentDiscountUnit` is `Normalized Units`, `USD`, or the read or write capacity unit for DynamoDB reserved capacity. `CommitmentDiscountType` is `Reserved Instance`, `Compute Savings Plan` or `EC2 Instance Savings Plan`.

**Region.** A Savings Plan's recurring fee and its unused commitment belong to no region: `RegionId` is `global` and `RegionName` is `Any`, for Compute and EC2 Instance plans alike, matching the `product` map of CUR 2.0's `SavingsPlanRecurringFee`. A CloudFront row has its [edge geography](#cloudfront-edge-geographies) in `RegionName` and that geography's region code in `RegionId`, where CUR 2.0 has no region code. An EC2 Instance plan's own region still appears in `ChargeDescription`. A one-time Savings Plan fee has the plan's region, or none for a Compute plan, and reservation rows have the reservation's region.

**Charge period.** Recurring Savings Plan fees and unused commitment are hourly. A reservation's monthly fee covers the hours it was active in the month. Its upfront fee runs from the purchase to the end of the term, so `ChargePeriodEnd` is past `BillingPeriodEnd`, as in CUR 2.0. A one-time Savings Plan fee covers the hour of the purchase.

The three cost bases reconcile over a billing period: `SUM(BilledCost)` is the invoiced cash, `SUM(EffectiveCost)` the amortized cost, and `SUM(ListCost)` the public On-Demand cost — each equal to the corresponding CUR 2.0 total. The exception is `SUM(ListCost)` in v1.2, which also includes [Savings Plan fees and unused commitment](#focus-12-the-aws-export-table).

### Discounts

A scenario that declares a [`discount`](scenarios.md#discount) pays less than the public On-Demand rate, and the reduced price is reflected in the charge itself, as FOCUS's [Discount Handling](https://focus.finops.org/docs/specification/v1-4/sections/appendix/discount-handling/) appendix asks — never as a separate offsetting row:

| Column | A discounted charge carries |
|---|---|
| `BilledCost`, `ContractedCost`, `EffectiveCost` | The public amount net of the rate |
| `ContractedUnitPrice` | The net unit price, when the row prices a unit |
| `ListCost`, `ListUnitPrice` | Unchanged: the public On-Demand price |

Every charge shape follows the rule: uncovered usage; usage a commitment covered (`BilledCost` stays 0 while `EffectiveCost` is net of the rate); an unused commitment; a commitment purchase, whose cash fee is net; and, when the scenario sets `include_marketplace: true`, a Marketplace fee. `discount.services` moves one service's rate, and a service the scenario leaves at rate 0 is billed at list. The discount itself never becomes a `Credit` row — FOCUS represents it as reduced pricing — so `ChargeCategory` keeps the values the rows already have, and any `Credit`, `Adjustment` or `Tax` rows a scenario also declares are unaffected by it except in the base they are computed from (see [Credit, refund and tax charges](#credit-refund-and-tax-charges)).

Across a billing period `SUM(BilledCost)` is therefore the cash after the discount, `SUM(EffectiveCost)` the recognized cost after it, and `SUM(ListCost)` the public On-Demand total. Each agrees with CUR 2.0's total, but not per row: CUR 2.0 keeps the gross in `line_item_unblended_cost` and adds a negative `EdpDiscount` / `PrivateRateDiscount` line item, so compare aggregates (or `SUM(line_item_net_unblended_cost)`) rather than per-row `BilledCost` with `line_item_unblended_cost`.

### Marketplace charges

Each CUR 2.0 [Marketplace line item](#aws-marketplace-line-items) has one FOCUS row, written after the billing period's other rows:

| Subscription | `ChargeCategory` | `ChargeFrequency` | `PricingUnit` | `ConsumedQuantity` | `RegionId` | `ChargePeriodStart`/`End` |
|---|---|---|---|---|---|---|
| Hourly | `Usage` | `Usage-Based` | `Hours` | `1` | The subscription's region | One hour |
| Monthly | `Purchase` | `Recurring` | `Months` | null | null: an account-level purchase | The charge to the start of the next calendar month |

`ServiceProviderName` is the seller and `ServiceName` the listing's product name, with `ServiceCategory` `Other` and `ServiceSubcategory` `Other (Other)`. `InvoiceIssuerName` stays `Amazon Web Services, Inc.`, because AWS invoices Marketplace purchases. `HostProviderName` is null, since CURGen does not know where a seller runs its product. `InvoiceId` is the same seller invoice as the matching CUR row: the Marketplace usage invoice for an hourly `Usage` row, and the seller's `Purchase` invoice for a monthly fee. No commitment applies, so `BilledCost`, `EffectiveCost`, `ListCost` and `ContractedCost` are all the charged amount. A discount reaches a Marketplace row only when the scenario sets `include_marketplace: true`, and then those four metrics are the seller's price net of the rate while `ListCost` stays the listing price. Unlike a commitment purchase, a Marketplace `Purchase` row is not amortized, so its `EffectiveCost` is not zero. A run with subscriptions appends an AWS Marketplace section to the FOCUS README.

### Credit, refund and tax charges

A run that declares adjustments writes one FOCUS row per credit, refund or tax record, after the period's other rows:

| CUR type | `ChargeCategory` | `ChargeFrequency` | `ChargePeriodStart`/`End` |
|---|---|---|---|
| `Credit` | `Credit` | `One-Time` | The billing period clipped to the run |
| `Refund` | `Adjustment` | `One-Time` | The whole calendar billing period |
| `Tax` | `Tax` | `One-Time` | The whole calendar billing period |

`BilledCost`, `EffectiveCost`, `ListCost`, `ContractedCost` and `PricingCurrencyEffectiveCost` are all the signed amount; unit prices, quantities and the `Sku*` columns are null. `ChargeClass` stays null: an adjustment is not a correction to a closed period. `ChargeDescription` stays `<tax_type> on <billing entity> charges` for tax and the credit or refund name otherwise. The charge periods are those of the CUR rows. `InvoiceId` matches the matching CUR row: the plain monthly AWS invoice for credits and AWS tax, the refund invoice for a refund, and the seller's Marketplace invoice for a tax row on Marketplace charges. `ServiceName`/`ServiceCategory`/`ServiceSubcategory` come from the CUR product code, exactly as on a usage row, and a Marketplace adjustment keeps the listing's name, category and seller. Daily granularity passes these rows through unchanged: they already span more than an hour, or are one-time. The amounts themselves are the after-discount ones: a credit or tax row is computed from the charge net of a declared [`discount`](scenarios.md#discount), so the same scenario yields smaller adjustments with a discount than without.

### AWS Support charges

Each CUR 2.0 [Support line item](#aws-support-line-items) has one FOCUS row, written after the billing period's usage, commitment, Marketplace and adjustment rows:

| Column | Support value |
|---|---|
| `ChargeCategory` | `Usage` |
| `ChargeFrequency` | `Usage-Based` |
| `PricingCategory` | `Standard` |
| `PricingUnit`, `ConsumedUnit` | `Months` |
| `PricingQuantity`, `ConsumedQuantity` | `1` |
| `ServiceName` | The plan's CUR product name: `AWS Support (Developer)`, `AWS Support (Business)`, `AWS Support (Enterprise)` or `AWS Enterprise On Ramp` |
| `ServiceCategory`, `ServiceSubcategory` | `Management and Governance`, `Support` |
| `ResourceId`, `ResourceName`, `ResourceType`, `RegionId`, `RegionName`, `AvailabilityZone`, `Tags` | null |
| `SkuMeter` | `Support` |
| `ListUnitPrice`, `ListCost`, `PricingCurrencyListUnitPrice` | The gross plan fee |
| `ContractedUnitPrice`, `PricingCurrencyContractedUnitPrice`, `ContractedCost`, `BilledCost`, `EffectiveCost`, `PricingCurrencyEffectiveCost` | The fee net of a declared discount; equal to the gross fee without one |

`ChargeDescription` is the plan's product name. Commitment columns and `ChargeClass` stay null. The charge period is the whole calendar billing period, even when the run covers only part of the month. CUR 2.0 ends the same period at `23:59:59`; FOCUS ends are exclusive, so `ChargePeriodEnd` is the next midnight. The row has its own `InvoiceDetailId`, continues the period's sequence, and is unchanged by daily granularity. Support stays outside the credit, refund and tax bases, as in CUR 2.0. AWS does not publish what its FOCUS export writes for the plan fee, so the row's charge category, charge frequency, pricing category, quantity and unit are assumptions. `Usage-Based` and `Standard` follow from the category: they are what AWS's export gives a `Usage` charge that has no commitment and is not Spot. CUR 2.0 writes the unit `Dollar` on this row and FOCUS writes `Months`, so the two formats still differ here.

### Split cost allocation charges

With `output.split_cost_allocation` (or `--split-cost-allocation`) on, FOCUS splits the same hosts CUR 2.0 does (see [Split cost allocation](#split-cost-allocation-opt-in)): EKS node groups, and EC2 instances tagged `ecs-cluster` that run EC2-launch tasks. The pods, tasks and shares are the same in both formats, but the rows are shaped differently. CUR 2.0 keeps the host's rows and adds zero-cost rows beside them. FOCUS **replaces** the host's charge (the *origin charge*) with *allocated charges* that carry the money, as its Data Generator-Calculated Split Cost Allocation Handling attribute requires.

Each host charge becomes one row per pod or task, in ARN order, then one row for unused capacity when there is any:

| Column | Pod or task row | Unused-capacity row |
|---|---|---|
| `ResourceId` and every other dimension and unit price | The host charge's own value | The same |
| Costs, `ConsumedQuantity`, `PricingQuantity`, `CommitmentDiscountQuantity` | The workload's share | The unused share |
| `AllocatedMethodId` | `curgen-split-cost-v1` | The same |
| `AllocatedMethodDetails` | The workload's shares | The unused shares |
| `AllocatedResourceId` | The pod or task ARN | null |
| `AllocatedResourceName` | The pod name, or the task ARN, since a task has no name | null |
| `AllocatedServiceName` (1.5) | `Amazon Elastic Kubernetes Service` or `Amazon Elastic Container Service` | The same |
| `AllocatedTags` | The workload's `aws:eks:*` or `aws:ecs:*` labels | null |

The one exception is `InvoiceDetailId`: every row gets its own, as everywhere else in the file, rather than repeating the host charge's. The host's own tags stay in `Tags` and are not repeated in `AllocatedTags`.

**The method, `curgen-split-cost-v1`.** The host hour's cost is weighted 9:1 between a vCPU and a GB of memory. In each of the two, a workload's share is the larger of what it requested and what it used, over the host's capacity (or over the total, if that is more). What is left is unused. `AllocatedMethodDetails` lists the two parts:

```json
{"Elements":[{"AllocatedRatio":0.086538461538,"UsageQuantity":0.5,"UsageUnit":"vCPU-Hours"},{"AllocatedRatio":0.019230769231,"UsageQuantity":1.0,"UsageUnit":"GB-Hours"}]}
```

A row's share of the host charge is the sum of its `AllocatedRatio`s, and the ratios of all rows of one host charge add up to exactly 1. The same shares split every charge of the host hour: on-demand, Reserved Instance covered, Savings Plan covered, discounted or not.

**Reconciliation.** Costs and quantities are divided in units of the tenth decimal, with the remainder assigned by the largest-remainder method, so summing the allocated rows of a host charge gives exactly that charge. Per workload, `EffectiveCost` matches CUR 2.0's `split_line_item_net_split_cost` (vCPU plus GB) and `ListCost` matches `split_line_item_public_on_demand_split_cost`, to rounding. CUR 2.0's unused cost is spread over the workload rows; in FOCUS it is the row with a null `AllocatedResourceId`.

**Not split.** These rows keep null `Allocated*` columns:

- a host hour with no task on it, which stays one row for the host;
- unused commitment, commitment purchases, and credits, refunds and tax, even a refund that names a host, because they are not a host's usage;
- Fargate tasks, which already bill as their own rows, and EBS volumes attached to a host.

**Daily granularity.** The host's hours are rolled up first, then split. Each hour's shares are weighted by the quantity it billed, and `UsageQuantity` is the day's total. Hours with no task on the host stay in a separate row for that day.

### FOCUS 1.2: the AWS export table

v1.2 follows the schema AWS publishes for `FOCUS_1_2_AWS`, the FOCUS 1.2 table of AWS Data Exports: its columns, their order and their types. The rows and amounts are those of v1.4 and v1.5, with these differences:

- **Usage types.** Filter or group by `SkuMeter` as you would by `line_item_usage_type` in CUR 2.0. [AWS moved the usage type into this column in FOCUS 1.2](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-migrating.html). The `x_Meter` entry in `SkuPriceDetails` keeps the generic label.
- **AWS columns.** `x_ServiceCode` and `x_Operation` are the `line_item_product_code` and `line_item_operation` CUR 2.0 writes for the same charge, null where that is blank. On a discounted charge `x_Discounts` is a one-entry map from the discount's CUR key (`edp_discount` or `private_rate_discount`) to the amount taken off, which is negative: `BilledCost` minus that amount is the charge before the discount.
- **Provider columns.** `ProviderName` and `PublisherName` take the place of `ServiceProviderName` and `HostProviderName`. `ProviderName` is always `AWS`. `PublisherName` is `Amazon Web Services, Inc.`, or the seller on a Marketplace charge. Both spellings match the FinOps Foundation's public [sample of an AWS FOCUS 1.0 export](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data), and AWS's [migration guide](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-migrating.html) lists no change to either column in 1.2.
- **Savings Plan charges.** `ServiceName` is `Savings Plans for AWS Compute usage` on every Savings Plan fee and on unused commitment. The hourly fee and unused commitment have `PricingUnit` `Hours` and `PricingQuantity` `1`. `ListCost` is the fee or the unused amount, `ContractedCost` is the same net of any discount, and the fee has `CommitmentDiscountStatus` `Used`. These values follow the FOCUS 1.0 sample linked below, and the migration guide lists no change to them. A daily row counts the hours it adds up, and its unit prices are the average over those hours.
- **List cost total.** Because of those rows, `SUM(ListCost)` in v1.2 is CUR 2.0's public On-Demand total plus the Savings Plan's hourly fees and unused commitment. To get the On-Demand total, leave out rows whose `ServiceName` is `Savings Plans for AWS Compute usage`.
- **Types.** Costs, prices and quantities are doubles, so compare sums with a tolerance. `Tags` and `SkuPriceDetails` are string maps and timestamps have millisecond precision.
- **No split rows.** The table has no `Allocated*` columns and AWS offers no split cost option for it, so a container host's charge stays one row even when [split cost allocation](#split-cost-allocation-charges) is on. Other versions in the same run are still split, so v1.2 can have fewer rows than they do.
- **No AI properties.** `SkuPriceDetails` omits the FOCUS 1.5 model properties, as v1.4 does.

AWS's documentation does not settle every value, and CURGen has not been checked against a real FOCUS 1.2 export. These are assumptions: the keys and sign of `x_Discounts`, and the keys in `SkuPriceDetails`. File names, compression and the partition layout are CURGen's own, and AWS's `MONTHLY` granularity is not offered.

### Known gaps

FOCUS output is complete for what CURGen simulates. Everything below follows from a feature CURGen does not simulate.

**Present-but-null columns.** Each one is null because the feature it describes is not modelled. For the `Conditional` columns, null is what FOCUS requires when a charge does not involve that feature.

| Columns | Null because |
|---|---|
| `ChargeClass` | CURGen emits no corrections to a closed billing period. FOCUS requires `ChargeClass` to be null on every row that is not a correction, so this column is conformant, not missing. |
| `CredentialId`, `PrincipalId`, `RequesterDetails` (1.5 only) | CURGen does not model request credentials, IAM principals or request-context properties. |
| `ContractApplied` | CURGen applies a scenario-level discount rate rather than modelling contract commitments, so there is no contract for a charge to reference (see [Discounts](#discounts)). |
| `CommitmentProgramEligibilityDetails` | Not populated. CURGen does not publish which commitment programs each usage row is eligible for, even though the Reserved Instances and Savings Plans it does model are applied correctly. |

**Charge categories.** Rows are `Usage` and `Purchase` (see [Commitment charges](#commitment-charges)), plus `Credit`, `Adjustment` and `Tax` when the scenario declares credits, refunds or tax (see [Credit, refund and tax charges](#credit-refund-and-tax-charges)). `ChargeClass` stays null everywhere, because CURGen never corrects a closed billing period.

**Service identity.** `ServiceName`, `ServiceCategory` and `ServiceSubcategory` follow the AWS product code CUR 2.0 emits as `line_item_product_code`, the same way AWS's own FOCUS export names services. Every row billed under `AmazonEC2` is therefore `Amazon Elastic Compute Cloud` / `Compute` / `Virtual Machines` -- EC2 instances, EBS volumes, NAT Gateways and EKS node groups alike. `AmazonEKS` is `Amazon Elastic Kubernetes Service` (the control plane), `AmazonECS` is `Amazon Elastic Container Service`, `AmazonBedrock` is `Amazon Bedrock` / `AI and Machine Learning` / `Generative AI`, `AmazonAthena` is `Amazon Athena` / `Analytics` / `Data Processing`, `AWSGlue` is `AWS Glue` / `Analytics` / `Data Processing`, and `AmazonSageMaker` is `Amazon SageMaker` / `AI and Machine Learning` / `Machine Learning`. Marketplace rows keep the listing's product name. `SkuId` is derived from the service name, among other inputs, so it changes wherever the service name does; match FOCUS to CUR 2.0 on `ResourceId`.

**Validation.** The upstream `focus-validator` (run by `make focus-validate`) targets the 1.4 rule set and passes except for two rules that ask for `PublisherName` and `ProviderName`. Neither is part of the 65-column FOCUS v1.4 or 69-column v1.5 Cost and Usage dataset. The validator pins older DuckDB and Polars versions than CURGen uses, so it runs in an isolated `uvx` environment; it validates the v1.4 and v1.2 files. Against the 1.2 rule set, three failures are expected on any run: `InvoiceId-C-004-C`, whose condition the rule set leaves out, and `BilledCost-C-005-C` with its parent `BilledCost-C-000-M`, which treat a charge as third-party whenever `ProviderName` and `InvoiceIssuerName` are spelled differently. A monthly Marketplace fee adds `EffectiveCost-C-005-C`, which expects a purchase to be amortized onto usage.

**Spec version.** The output defaults to FOCUS v1.5, with v1.4 and v1.2 selectable. All target the Cost and Usage dataset; the v1.5 delta is the four Conditional columns listed above, of which only `AllocatedServiceName` is ever populated.

### Path pattern

FOCUS is partitioned by calendar month in the same shape as CUR 2.0:

```
focus/
├── data/BILLING_PERIOD={YYYY-MM}/
│   ├── curgen-focus-v1_2.<codec>.parquet      # only when 1.2 is requested
│   ├── curgen-focus-v1_4.<codec>.parquet      # only when 1.4 is requested
│   └── curgen-focus-v1_5.<codec>.parquet      # only when 1.5 is requested (the default)
├── metadata/BILLING_PERIOD={YYYY-MM}/
│   ├── curgen-focus-Manifest-v1_2.json
│   ├── curgen-focus-Manifest-v1_4.json
│   └── curgen-focus-Manifest-v1_5.json
└── README.md                          # names the version(s) written
```

`<codec>` is the run's `output.focus.compression`, `zstd` by default. It is independent of `output.cur.compression`, and the [write settings](#write-settings) are otherwise the same as CUR 2.0's. Files written before spec 3.44 have no codec in their name; `curgen query` reads both.

There is one partition per calendar month that the simulation window `[start, end)` overlaps, even if no usage falls in it, and one data file plus one manifest per requested version inside that partition. A row belongs to the month its `ChargePeriodStart` falls in. Hourly rows start on the hour, so they never cross a month; a daily row is a UTC day or less and never crosses one either. Tax, refund, AWS Support and monthly fee rows span further, but end no later than the first instant of the next month. The upfront reservation fee is the only row that ends after its billing period: it covers the whole term. `BillingPeriodStart` / `BillingPeriodEnd` are the full calendar month (first of the month 00:00 UTC to the first of the next month), even when the run covers only part of it. `InvoiceId` is the same 10-digit invoice ID as CUR 2.0's `bill_invoice_id` for the matching row — the plain monthly AWS invoice, or the refund, Marketplace usage, Marketplace `Purchase` or Marketplace tax invoice — and `InvoiceDetailId` is unique across the period.

Each `curgen-focus-Manifest-v<version>.json` holds:

| Field | Meaning |
|---|---|
| `exportName` | `"curgen-focus"` |
| `billingPeriod` | `{"start", "end"}`: the month's bounds, ISO 8601 UTC |
| `dataFiles` | that month's data file for this version, relative to `focus/` |
| `rowCount` | the total rows in `dataFiles` for this version |
| `columns` | `[{"name", "type"}]` for every column of this version, in pinned order |

As with CUR 2.0, a `BILLING_PERIOD=` directory is read as a hive partition by default; pass `partitioning=None` (pyarrow) or `hive_partitioning=false` (DuckDB) if you need exactly the pinned schema. `curgen query` already does.

All three agreements are asserted in `tests/test_cli_focus.py`; the partition layout and CUR reconciliation at scale are asserted in `tests/test_focus_scale.py`.

`focus/README.md` carries a caveat that any consumer must read before trusting a passing FOCUS validator, and it differs by run. A **commitment-free** run gets the thinness caveat: with no reservations or Savings Plans and no discount, every row has `EffectiveCost == BilledCost == ContractedCost == ListCost` and `ChargeCategory == "Usage"`. A **commitment-aware** run gets the commitment caveat instead, describing the four charge shapes above and the ways `BilledCost`, `EffectiveCost` and `ListCost` diverge. A run that declares a discount gets a caveat describing the reduced prices on its charges, combined with the commitment one when the run has both. A run that declares credits, refunds or tax gets a section appended to whichever caveat applies, describing the extra charge categories, and so does a run that splits container host charges. Either way the README names every version written in that run, and a green validator proves schema, structural and commitment-discount conformance only; capacity reservations remain out of scope.

`curgen query` (§1, above) registers a versioned DuckDB view for each FOCUS version present (`focus_v1_2`, `focus_v1_4`, `focus_v1_5`) across all of that version's monthly partitions, plus a `focus` view over the **highest version present** (1.5 if it was written).

---

## 2. Ground Truth

### Path Pattern
```
ground_truth/ground_truth_{YYYY-MM-DD}.jsonl
```

**Examples:**
- `ground_truth/ground_truth_2024-01-15.jsonl`

### File Format
- **Format:** JSONL (one JSON object per line)
- **Compression:** None
- **Encoding:** UTF-8

### Record Types

Every record except the commitment lifecycle records (`commitment_purchase`, `commitment_exchange`, `commitment_expiration`), `marketplace_charge`, `one_time_charge`, `billing_adjustment` and `extended_support` (see below) shares this envelope: `timestamp` (ISO 8601 UTC with `Z`), `event_type`, `resource_id`,
`resource_type`, `cost_delta`, `cause`. `resource_type` is **the AWS service type** — `"ec2"`,
`"ebs"`, `"lambda"`, `"elb"`, `"rds"`, `"s3"` — *not* a per-resource model name. There is no
`"ec2_instance"`; match on `"ec2"`.

**`cause` values.** On a `state_change` or `tag_change` record, `cause` names what triggered the change:

| `cause` | Meaning |
|---|---|
| `scripted_event` | A scenario `scripted_events` action, a direct director call, or a scenario-declared traffic flow. Also the fallback when no cause was recorded. |
| `stochastic_event` | An event executed from the scenario's `stochastic_events` timeline. A later scripted change to the same resource reports `scripted_event` again. |
| `automatic_restart` | The RDS seven-day automatic restart of a stopped instance. |
| `demand` | Demand-driven re-pricing, written as a `state_change` with the state repeated (see Demand Change Event below). |
| `spot_price` | Daily EC2 Spot re-pricing, written as a `state_change` with the state repeated (see Spot Price Change Event below). |
| `schedule` | A scheduled AWS Glue job or crawler run starts, ends, or reaches a partly used last hour, written as a `state_change` with the state repeated (see Scheduled Run Event below). |
| `capacity_reservation` | An EC2 capacity reservation gained or lost an instance, written as a `state_change` with the state repeated (see Capacity Reservation Event below). |

A delayed transition inherits the `cause` that started it. That covers the delayed `PENDING` → `ACTIVE` completion of an RDS `automatic_restart`, a KMS key deletion scheduled by a scripted `delete_kms_keys` event, and the delayed completion of scripted create, stop, delete or update transitions: the first is `automatic_restart`, and the rest are `scripted_event`; delayed transitions of a `stochastic_event` are `stochastic_event`.

Other record types keep their existing causes: commitment lifecycle records are always `scripted_event`, Marketplace records use `marketplace_subscription`, and support charges use `support_plan`.

Individual record types then add their own fields:

**State Change Event:**
```json
{
  "timestamp": "2024-01-15T12:00:00Z",
  "event_type": "state_change",
  "resource_id": "i-0123456789abcdef0",
  "resource_type": "ec2",
  "previous_state": "pending",
  "new_state": "running",
  "cost_delta": 0.096,
  "cause": "scripted_event",
  "instance_type": "m5.large"
}
```

`cause` is the trigger that produced this change, not always `scripted_event`; see the
`cause` values table above. `previous_state` equals the `new_state` of the resource's preceding
`state_change` record, so a resource's records form an unbroken chain.

When a scenario deletes a resource and creates it again under the same fixed name, both report the
same `resource_id`. The first one's chain ends with `new_state` `terminated`, and the next record
with that ID starts the new resource's chain, with its creation state on both sides. The bill works
the same way as on AWS: the ID is all the rows have in common, and a daily export merges the two
into one row for a day on which their usage, rate and tags are identical.

**Demand Change Event:** the demand process (see [`demand`](scenarios.md#demand) in the scenario
reference) re-prices metered attributes on a schedule without changing a resource's state. It
writes a `state_change` with the state repeated on both sides and `cause` `"demand"`. The record
adds a `demand` object explaining the re-pricing:

```json
{
  "timestamp": "2024-01-01T13:00:00Z",
  "event_type": "state_change",
  "resource_id": "arn:aws:lambda:us-east-1:123456789012:function:orders",
  "resource_type": "lambda",
  "previous_state": "active",
  "new_state": "active",
  "cost_delta": 0.000482234,
  "cause": "demand",
  "function_name": "orders",
  "runtime": "python3.12",
  "memory_mb": 256,
  "invocations_per_hour": 2050,
  "avg_duration_ms": 100,
  "demand": {
    "factor": 1.025,
    "attributes": {
      "invocations_per_hour": {"baseline": 2000.0, "value": 2050.0}
    },
    "baseline_hourly_cost": 0.001233335,
    "hourly_cost": 0.001264505
  }
}
```

| Field | Meaning |
|---|---|
| `demand.factor` | The elastic multiplier for the demand block, or the damped multiplier actually applied for autoscaled capacity. For a storage-only resource it is the cumulative growth against the baseline (`value / baseline`, or `1.0` when the baseline is zero). |
| `demand.attributes` | `{attribute: {"baseline": x, "value": y}}` for every metered attribute the demand process owns on that resource. `baseline` is the declared value or the value a scripted `update_*` last set; `value` is what the curve just wrote. |
| `demand.baseline_hourly_cost` | The resource's unblended, pre-commitment, pre-discount list cost for one hour priced with the baseline attribute values. |
| `demand.hourly_cost` | The same hourly list cost priced with the current attribute values. |

`cost_delta` is still the change from this resource's previous hourly cost, so demand records
continue to integrate with the hourly checkpoints. A scripted `update_*` event rebases the
baseline to its new value; its own `state_change` keeps `cause: "scripted_event"`.

**Scheduled Run Event:** a Glue job or crawler bills only while a run is in progress. Each hour in which
that charge changes writes a `state_change` whose state is repeated on both sides and whose `cause`
is `"schedule"`, with the change in the hour's cost in `cost_delta`. Runs that follow one another
without a break write no record between them. For an anomaly that changes a job or crawler,
`cost_delta_per_hour` counts the first rise a run causes, not every later start and end, which would
add up to zero. If no run is in progress when the anomaly strikes, that rise is the whole cost of the
next run's first hour, not the difference from what the run would have cost before.

**Spot Price Change Event:** a Spot instance's daily multiplier is re-priced with a
`state_change` whose state is repeated on both sides and whose `cause` is `"spot_price"`, with the
new hourly cost delta. It is a normal `state_change` record, never counts as an anomaly effect,
and carries the Spot keys below.

**Capacity Reservation Event:** a reservation has `resource_type` `capacity_reservation` and its
ARN as `resource_id`. Creating, resizing and cancelling it are ordinary `state_change` records.
When an instance fills it or leaves it, every other resource whose bill changed gets a
`state_change` with its state repeated and `cause: "capacity_reservation"`: launching an instance
into free capacity writes the instance's own record with its full cost, and one for the reservation
with the same amount negative. Reservation records carry `instance_type`, `instance_count` and
`used_count`; an instance in a reservation carries `capacity_reservation_arn`. An anomaly owns the
records its events caused, so launching into reserved capacity has a `cost_delta_per_hour` of zero.

**EBS Snapshot Event:** a snapshot has `resource_type` `ebs_snapshot` and its ARN as `resource_id`.
Creating and deleting one are ordinary `state_change` records; archiving and restoring repeat the
state on both sides. `standard_tier_gb` and `archive_tier_gb` are what it stores, and so bills, in
each tier after the change, and `source_volume_deleted` is true once its volume has been deleted. A
restore adds `retrieved_gb`, and leaving the archive before 90 days adds `early_delete_gb_hours`.
Those two bill for one hour: `cost_delta` includes them, and a second record an hour later takes them
out again. After an early delete, that second record repeats `terminated` on both sides and ends the
chain.

**Usage Tier Event:** when the month's combined usage of a meter reaches another
[volume tier](#monthly-volume-tiers), or a new month starts the count again, every resource using
that meter gets a `state_change` with its state repeated on both sides and `cause: "usage_tier"`.
`cost_delta` is the change in its hourly cost. `usage_tiers` lists what the resource pays in that
hour: `usage_type`, `tier` (1 is the first), `share` of the hour's usage and the unit `rate`. Like
`demand` and `spot_price` records, it never counts as an anomaly effect, with one exception: in the
first hour billed after an anomaly's own change, it is part of that anomaly's
`observed.cost_delta_per_hour`, so the figure matches the bill.

**One-Time Charge:** an S3 early deletion or lifecycle transition is billed once, so it is a
`one_time_charge` record, written at the start of the hour that bills it. It has an `amount` and no
`cost_delta`, because it does not change the hourly run rate. `charge_type` is `early_delete` or
`lifecycle_transition`:

```json
{
  "timestamp": "2026-03-03T00:00:00Z",
  "event_type": "one_time_charge",
  "resource_id": "raw-logs",
  "resource_type": "s3",
  "account_id": "100000000001",
  "charge_type": "lifecycle_transition",
  "usage_type": "Requests-Tier4",
  "operation": "S3-GIRTransition",
  "quantity": 15000000.0,
  "unit": "Requests",
  "rate": 2e-05,
  "amount": 300.0,
  "cause": "scripted_event"
}
```

The checkpoint of that hour has `one_time_cost`, the sum of these amounts. They are included in
`total_expected_cost` and, with commitments, in every other cost total. Other checkpoints do not
have the field. An anomaly whose events caused the charge has it in `observed.one_time_cost`.

**CloudWatch fields:** a metric group's `state_change` records carry `metric_namespace`,
`metric_count`, `monthly_requests` and `monthly_metrics_requested`, with the `account_id` and
`region` its bill rows are found by. Its `resource_id` and tags are CURGen's own and appear in no
bill row. Alarm records carry `alarm_name`, `alarm_type` and `metric_count`, and dashboard records
`dashboard_name` and `metric_count`.

**EC2 Spot fields:** an EC2 `state_change` or `tag_change` record for a Spot instance adds
`purchase_option: "spot"`. When the instance was terminated by `interrupt_spot_instances`, its
`state_change` records also carry `interrupted: true`. Neither key appears on an on-demand
resource's records, and `interrupted` is absent on a Spot instance terminated normally.

**Hourly Checkpoint:**
```json
{
  "timestamp": "2024-01-15T01:00:00Z",
  "event_type": "hourly_checkpoint",
  "hour": 1,
  "active_resources": 10,
  "total_expected_cost": 0.96,
  "total_on_demand_cost": 1.12,
  "total_amortized_cost": 0.96,
  "total_billed_cost": 0.82,
  "commitment_savings": 0.16,
  "ri_utilization_pct": 82.5,
  "sp_utilization_pct": 64.0,
  "ri_coverage_pct": 40.0,
  "sp_coverage_pct": 35.0,
  "cost_delta_from_previous_hour": 0.104,
  "changes_this_hour": 1,
  "demand_variation_cost": 0.0
}
```

`demand_variation_cost` is the hour's total demand variation: the sum across billable resources
of `hourly list cost at current attributes - hourly list cost at baseline attributes`. The costs
are unblended, before commitments and discounts, so `total_expected_cost - demand_variation_cost`
is the baseline-demand bill. The field is always present and is exactly `0.0` when demand is
disabled or no resource's attributes vary (for example an EC2-only world). To score a detector
against real changes, compare its findings with `total_expected_cost - demand_variation_cost`, or
ignore cost steps already explained by a `cause: "demand"` record.

When the commitment ledger is non-empty, a checkpoint gains eight cost and coverage fields:

| Field | Meaning |
|---|---|
| `total_on_demand_cost` | The hour priced at public On-Demand rates, with no commitment applied |
| `total_amortized_cost` | The hour's effective cost after commitment coverage, including amortized upfront fees and unused commitment |
| `total_billed_cost` | Cash invoiced for the hour: commitment purchases and recurring fees, not covered usage |
| `commitment_savings` | Cost avoided versus public On-Demand for the hour |
| `ri_utilization_pct` | Share of the hour's Reserved Instance commitment that was used |
| `sp_utilization_pct` | Share of the hour's Savings Plan commitment that was used |
| `ri_coverage_pct` | Share of the hour's eligible usage covered by Reserved Instances |
| `sp_coverage_pct` | Share of the hour's eligible usage covered by Savings Plans |

In that case `total_expected_cost == total_amortized_cost`, and `cost_delta_from_previous_hour` is an amortized-cost delta rather than a change in list price. With no commitments the six original fields and the plain On-Demand total are unchanged.

Checkpoint totals are pre-discount, pre-adjustment and pre-support. The table shows which charges each cost total includes; `total_on_demand_cost`, `total_amortized_cost` and `total_billed_cost` exist only when the commitment ledger is non-empty, while `total_expected_cost` and `marketplace_cost` exist in both paths. They are not invoice totals: use `billing_periods[].billed_invoice` in [`contract_truth.json`](#contract-truth-contract_truthjson) for the invoice.

| Charge | `total_on_demand_cost` | `total_amortized_cost` / `total_expected_cost` | `total_billed_cost` |
|---|---|---|---|
| On-demand usage | Included at public On-Demand | Included at effective cost | Included |
| EC2 Spot usage | Included at the Spot rate (same as Fargate Spot) | Included at the Spot rate | Included |
| RI-covered usage | Included at public On-Demand | Included at amortized effective cost | Excluded (covered rows have no cash) |
| Savings Plan covered usage | Included at public On-Demand | Included at effective cost | Excluded (covered and negation rows cancel) |
| RI recurring fee | Excluded | Unused part only (the used part is in the covered usage above) | Included (accrues hourly, billed monthly as `RIFee`) |
| Savings Plan recurring fee | Excluded | Unused part only (the used part is in the covered usage above) | Included (hourly recurring cash; an upfront portion is billed only as the purchase fee) |
| Amortized upfront fees | Excluded | Unused part only (the used part is in the covered usage above) | Excluded |
| One-off upfront purchase fees (`Fee`, `SavingsPlanUpfrontFee`) | Excluded | Excluded (their amortization is included) | Included in the purchase hour |
| S3 early deletion and lifecycle transitions | Included in the hour that bills them | Included in the hour that bills them | Included in the hour that bills them |
| Marketplace hourly fees | Included | Included | Included |
| Marketplace monthly fees | Excluded | Excluded | Excluded (emitted as a `marketplace_charge` event and a CUR `Fee` row) |
| EDP / private-pricing discount | Excluded (pre-discount) | Excluded (pre-discount) | Excluded (pre-discount) |
| Credits, refunds and tax | Excluded | Excluded | Excluded |
| AWS Support plan fee | Excluded | Excluded | Excluded |

Hour 0 can be a pre-usage snapshot when resources are created by scripted events at hour 0
(for example `consolidated_billing`): `active_resources` counts them, cost is `0.0`, and the first
billable hour is hour 1. Baseline resources bill from hour 0.

`commitment_savings` can be negative in a Savings Plan's first hour: the amortized commitment
(unused commitment and any upfront amortization) can exceed the public On-Demand cost the plan
covered in that hour. It is still `total_on_demand_cost - total_amortized_cost`, and the
Marketplace hourly fee cancels out of both sides.

A checkpoint at hour *H* reports the delta of the hour that just closed, so an event scripted at
hour *H-1* first appears in the checkpoint at *H*. `cost_delta` on a state change is non-zero
only when the transition crosses the billable boundary (non-billable → billable, or the reverse);
transitions between two billable states report `0.0` even when the priced attributes changed.
A demand change is the deliberate exception: it always reports the change in hourly cost it
caused, even though both states are identical, because the attribute mutation is a real cost
step on the bill.

**Tag Change Event:**
```json
{
  "timestamp": "2024-01-15T12:00:00Z",
  "event_type": "tag_change",
  "resource_id": "i-0123456789abcdef0",
  "resource_type": "ec2",
  "added_tags": {"environment": "production"},
  "modified_tags": {},
  "removed_tags": [],
  "cost_delta": 0.0,
  "cause": "scripted_event",
  "instance_type": "m5.large"
}
```

`cause` carries the change's actual cause, resolved the same way as for a `state_change`
record; scripted tag modifications are the reachable source today, so it is `scripted_event` in
practice.

**Commitment Event:**
```json
{
  "timestamp": "2024-01-01T00:00:00Z",
  "event_type": "commitment_purchase",
  "commitment_id": "0a1b2c3d4e5f",
  "commitment_arn": "arn:aws:ec2:us-east-1:123456789012:reserved-instances/0a1b2c3d4e5f",
  "commitment_family": "reserved_instance",
  "commitment_name": "baseline-web-ri",
  "owner_account_id": "123456789012",
  "term": "1yr",
  "payment_option": "Partial Upfront",
  "start_time": "2024-01-01T00:00:00Z",
  "end_time": "2025-01-01T00:00:00Z",
  "cause": "scripted_event",
  "service": "ec2",
  "region": "us-east-1",
  "instance_type": "m5.large",
  "count": 10,
  "scope": "Availability Zone",
  "offering_class": "standard"
}
```

`commitment_purchase`, `commitment_exchange` and `commitment_expiration` describe the commitment
ledger, so they carry no `resource_id`, `resource_type` or `cost_delta`. All share these fields:

| Field | Meaning |
|---|---|
| `commitment_id` / `commitment_arn` | Short ID and full ARN of the commitment |
| `commitment_family` | `reserved_instance` or `savings_plan` |
| `commitment_name` | Scenario-level name the commitment was declared under |
| `owner_account_id` | Account the commitment belongs to |
| `term` | Committed term, for example `1yr` or `3yr` |
| `payment_option` | `All Upfront`, `Partial Upfront` or `No Upfront`, or `Heavy Utilization` for DynamoDB reserved capacity |
| `start_time` / `end_time` | ISO 8601 UTC term bounds with `Z` |
| `cause` | Always `scripted_event` for a commitment lifecycle record |

Reserved Instance records add `service`, `region`, `instance_type`, `count`, `scope` and
`offering_class` (`scope` is `Region` or `Availability Zone`; `offering_class` is `standard` or
`convertible`). Savings Plan records add `offering_type` (`ComputeSavingsPlans` or
`EC2InstanceSavingsPlans`), `hourly_commitment` (a decimal string), `region` and
`instance_type_family`. Expirations are deduplicated: a commitment expired by script and again by
the term-end scan reports one `commitment_expiration` record, not two.

A `commitment_exchange` record describes the reservation the exchange returned and adds
`source_commitment_ids`, the reservations it replaced; `source_value` and `target_value`, the
upfront and hourly value left on each side in USD; and `true_up`, the one-time charge (`0.0` when
there is none). The replaced reservations write no `commitment_expiration`.

**Marketplace Events:** a scenario with `marketplace_subscriptions` adds three things.

- A subscription's start and cancellation are `state_change` records with `resource_type` `marketplace_subscription`, `resource_id` its agreement ID (`agmt-...`), states `pending` → `active` → `cancelled`, and `cause` `marketplace_subscription`. `cost_delta` is the hourly fee for an hourly subscription and `0.0` for a monthly one. A subscription still active when the run ends has no cancellation record.
- Every monthly fee is a `marketplace_charge` record with `line_item_type` `Fee` and the charged `amount`. It has no `cost_delta`: a fee is a one-off charge, not a change in the hourly run rate.
- Every `hourly_checkpoint` gains `marketplace_cost`, the hourly Marketplace fees for that hour. They are included in `total_expected_cost` and, with commitments, in `total_on_demand_cost`, `total_amortized_cost` and `total_billed_cost`. They leave `commitment_savings` and the utilization and coverage percentages unchanged.

All Marketplace records also carry `subscription_name`, `billing_entity`, `product_code`, `product_name`, `seller`, `account_id`, `region`, `pricing` (`hourly` or `monthly`) and `fee`:

```json
{
  "timestamp": "2024-02-01T00:00:00Z",
  "event_type": "marketplace_charge",
  "resource_id": "agmt-wksk8rnhzj1hiapqtdw1nda91",
  "resource_type": "marketplace_subscription",
  "line_item_type": "Fee",
  "amount": 1200.0,
  "cause": "marketplace_subscription",
  "subscription_name": "vulnerability-scanner",
  "billing_entity": "AWS Marketplace",
  "product_code": "jecnedlq6a45iil7tin2bgz7q",
  "product_name": "Example Vulnerability Scanner",
  "seller": "Example Security LLC",
  "account_id": "200000000000",
  "region": "us-east-1",
  "pricing": "monthly",
  "fee": 1200.0
}
```

**Billing Adjustment Record:** a scenario with `credits`, `refunds` or `tax` adds one record per adjustment line item, computed by the same function CUR 2.0 and FOCUS use:

```json
{
  "timestamp": "2024-01-31T00:00:00+00:00",
  "event_type": "billing_adjustment",
  "category": "refund",
  "name": "goodwill-refund",
  "period": "2024-01-01",
  "account_id": "100000000001",
  "product_code": "AmazonEC2",
  "billing_entity": "AWS",
  "amount": -0.4,
  "tax_type": null,
  "resource_id": null
}
```

`category` is `credit`, `refund` or `tax`. `period` is the billing period's first day. `amount` is signed: negative for credits and refunds, positive for tax. `tax_type` is set on tax records only, and `resource_id` on refund records that declare one. Hourly checkpoints keep their meaning: their totals are the run's charges *before* adjustments, and these records carry the adjustments themselves. A refund that names a resource which never billed to its account and product code fails the run.

**Support Charge:** a scenario with a [`support`](scenarios.md#support) plan adds one record per billing period, carrying the whole reconciliation — the gross base, any credits applied, the fee base the tiers saw, the marginal breakdown, the plan minimum and both the gross and net fee:

```json
{
  "timestamp": "2024-01-01T00:00:00+00:00",
  "event_type": "support_charge",
  "resource_id": "100000000001",
  "resource_type": "support",
  "cost_delta": 14816.2608,
  "cause": "support_plan",
  "plan": "enterprise",
  "billing_account": "100000000001",
  "billing_period_start": "2024-01-01T00:00:00+00:00",
  "billing_period_end": "2024-02-01T00:00:00+00:00",
  "gross_base": 158515.2,
  "credits_applied": 0.0,
  "fee_base": 158515.2,
  "tiered_fee": 15596.064,
  "minimum_fee": 15000.0,
  "fee": 15596.064,
  "discount_rate": 0.05,
  "net_fee": 14816.2608,
  "tiers": [
    {"lower": 0.0, "upper": 150000.0, "rate": 0.1, "chargeable": 150000.0, "amount": 15000.0},
    {"lower": 150000.0, "upper": 500000.0, "rate": 0.07, "chargeable": 8515.2, "amount": 596.064},
    {"lower": 500000.0, "upper": 1000000.0, "rate": 0.05, "chargeable": 0.0, "amount": 0.0},
    {"lower": 1000000.0, "upper": null, "rate": 0.03, "chargeable": 0.0, "amount": 0.0}
  ]
}
```

`tiers` lists every band of the plan's schedule, used or not, so `fee` is visible as its sum or the plan minimum, whichever is greater. `fee` is gross and `net_fee` applies the scenario discount; `credits_applied` and `fee_base` differ from `gross_base` only when the scenario sets `include_credits`. Hourly checkpoints exclude the support charge, so this record is the answer key for it.

**Extended Support:** every resource billed for [RDS or EKS Extended Support](scenarios.md#extended-support) gets one record per billing period in which it was billed. A run with no surcharge line writes none. When a fixed name is reused, each resource gets its own record, in creation order.

```json
{
  "timestamp": "2026-04-01T00:00:00Z",
  "event_type": "extended_support",
  "resource_id": "arn:aws:rds:us-east-1:100000000001:db:db-d11a6706",
  "resource_type": "rds",
  "billing_period_start": "2026-04-01T00:00:00Z",
  "billing_period_end": "2026-05-01T00:00:00Z",
  "account_id": "100000000001",
  "region": "us-east-1",
  "engine": "postgres",
  "engine_version": "11.22",
  "hours": 120,
  "cost": 192.0,
  "breakdown": [
    {"support_tier": "yr3", "db_instance_class": "db.r5.xlarge", "multi_az": true, "vcpus": 4, "usage_type": "ExtendedSupport:Yr3:PostgreSQL11", "hours": 120, "vcpu_hours": 960, "cost": 192.0}
  ]
}
```

| Field | Meaning |
|---|---|
| `timestamp` | The later of the billing period start and the simulation start. |
| `resource_type` | `rds` or `eks_cluster`. |
| `engine`, `engine_version` | `mysql` or `postgres` and the database version; `kubernetes` and the cluster's version for EKS. |
| `hours` | Hours in the period with a surcharge line. Hours follow the bill: a resource starting mid-hour is billed from the next hour, and one ending mid-hour is billed for that whole hour. |
| `cost` | The surcharge alone, at list price: the sum of `line_item_unblended_cost` on the resource's Extended Support `Usage` lines in the period. It is before discounts, credits and tax. Commitments never cover these lines. |
| `breakdown` | One entry per distinct usage type, instance class and Multi-AZ setting, in the order first billed, so a tier change within a period stays visible. `hours` and `cost` add up to the record's. |
| `breakdown[].support_tier` | `yr1_yr2` or `yr3`; `null` for EKS, which has one rate. |
| `breakdown[].db_instance_class`, `multi_az`, `vcpus` | The instance's shape; `vcpus` is the class's count, not doubled for Multi-AZ. All `null` for EKS. |
| `breakdown[].vcpu_hours` | The billed `line_item_usage_amount`, doubled for Multi-AZ; `null` for EKS. |

The cost excludes what the resource pays anyway: RDS instance hours, storage and IOPS, and the EKS `AmazonEKS-Hours:perCluster` hour, which is a separate meter. Unlike the support charge, the surcharge is already part of checkpoint totals and `state_change` deltas, so do not add this record to them. The record has no `cost_delta` or `cause`.

### Tag truth (`tag_truth.json`)

When ground truth is enabled and the scenario declares a
[`tagging_policy`](scenarios.md#tagging_policy), `GroundTruthObserver.finalize()` writes
`ground_truth/tag_truth.json` alongside the JSONL stream. With `--no-ground-truth` or
`output.ground_truth_enabled: false` no observer runs, so the file is not written. The JSONL
stream (`ground_truth_*.jsonl`) is unchanged.

**Path Pattern**
```
ground_truth/tag_truth.json
```

**File Format**
- **Format:** JSON (UTF-8, two-space indent)
- **Compression:** None

The file is deterministic — the same scenario and seed produce an identical file. The top-level
document is:

```json
{
  "schema_version": 1,
  "tagging_policy": { ... },
  "resources": [ ... ]
}
```

| Field | Meaning |
|---|---|
| `schema_version` | Always `1` |
| `tagging_policy` | Echo of the declared `tagging_policy` block |
| `resources` | One entry per resource, sorted by `resource_id` |

Each entry in `resources`:

```json
{
  "resource_id": "i-0123456789abcdef0",
  "resource_type": "ec2",
  "account_id": "123456789012",
  "canonical_tags": {"Environment": "production", "Name": "web-1"},
  "true_allocation": {
    "Application": null,
    "CostCenter": "infrastructure",
    "Environment": "production",
    "Owner": "platform-team"
  },
  "projected": {
    "untagged": false,
    "dropped_keys": ["Owner"],
    "key_spellings": {"Environment": "env"},
    "value_cases": {"CostCenter": "INFRASTRUCTURE"}
  },
  "activation": {"Application": "2024-01-08T00:00:00Z"}
}
```

| Field | Meaning |
|---|---|
| `resource_id`, `resource_type`, `account_id` | The resource's identity |
| `created_at` | ISO timestamp the resource was created. Present only when a reused name gives several entries the same `resource_id`; they are listed in creation order |
| `canonical_tags` | The resource's non-underscore canonical tags, including `Name` and `ecs-cluster` |
| `true_allocation` | Required key mapped to its canonical value, or `null` when the resource never canonically had that key |
| `projected.untagged` | Whether the `untagged_share` rule applied |
| `projected.dropped_keys` | Sorted canonical non-protected keys absent due to the untagged rule or `missing_key_rate`; protected keys are never listed |
| `projected.key_spellings` | Canonical key to shown key, only where a variant changed the spelling; absent means the canonical spelling |
| `projected.value_cases` | Canonical key to shown value, only where the value's case changed; absent means unchanged |
| `activation` | Every `activation_days` key mapped to its UTC-midnight ISO timestamp |

`canonical_tags` is the resource's canonical tag map without internal underscore-prefixed keys;
`Name` and `ecs-cluster` remain. `true_allocation` answers each required key from canonical tags
only — it is `null` when the key was never canonically present, including keys supplied only by
`default_tags`, so it always records what the resource truly had. `projected` explains the messy projection behind the bill's tags, and
`activation` records each activation key's UTC-midnight boundary.

The per-resource description and `projected` are a steady-state snapshot of the resource's final
canonical tags, not a time series: the activation gate is ignored there, while output rows are
time-gated and show the key only from its activation boundary onward. A script that modifies tags
mid-run is reflected in the final `canonical_tags`. When the bill's tags differ from
`true_allocation`, `projected` records whether the cause was an untagged resource, a dropped required
key, a variant spelling or a case change.

### Contract truth (`contract_truth.json`)

When ground truth is enabled and the run has at least one contract feature — a `discount`, `credits`, `refunds`, `tax`, a `support` plan, `marketplace_subscriptions`, or any commitment in the ledger (including one purchased by a scripted event) — `GroundTruthObserver.finalize()` writes `ground_truth/contract_truth.json`. Otherwise none is written. With `--no-ground-truth` or `output.ground_truth_enabled: false` no observer runs, so the file is not written. The JSONL stream, CUR 2.0, FOCUS and `manifest.json` are unchanged.

**Path Pattern**
```
ground_truth/contract_truth.json
```

**File Format**
- **Format:** JSON (UTF-8, two-space indent)
- **Compression:** None

The file is a factual record, deterministic for the same scenario and seed. Timestamps are UTC ISO 8601 with a trailing `Z`. Every top-level key is always present; an inapplicable value is `null` or `[]`. It never contains savings estimates or recommendations.

```json
{
  "schema_version": 1,
  "currency": "USD",
  "discount": {
    "kind": "edp",
    "line_item_type": "EdpDiscount",
    "description": "Enterprise Discount Program discount",
    "default_rate": 0.06,
    "service_rates": {"ebs": 0.0, "ec2": 0.1},
    "include_marketplace": false,
    "exempt_line_item_types": ["SavingsPlanCoveredUsage", "SavingsPlanNegation"]
  },
  "commitments": [
    {
      "kind": "savings_plan",
      "commitment_id": "280bcfdc-cc31-a053-d342-cd4c9603777d",
      "arn": "arn:aws:savingsplans::200000000000:savingsplan/280bcfdc-cc31-a053-d342-cd4c9603777d",
      "name": "sp-compute",
      "owner_account_id": "200000000000",
      "service": null,
      "offering_type": "ComputeSavingsPlans",
      "offering_class": null,
      "term": "1yr",
      "payment_option": "No Upfront",
      "start": "2023-12-31T06:00:00Z",
      "end": "2024-12-30T06:00:00Z",
      "sharing_enabled": true,
      "purchased_during_run": false,
      "region": null,
      "availability_zone": null,
      "instance_type": null,
      "instance_type_family": null,
      "operating_system": null,
      "tenancy": null,
      "engine": null,
      "deployment_option": null,
      "scope": null,
      "count": null,
      "hourly_commitment": 0.05,
      "upfront_amount": 0.0,
      "recurring_hourly_amount": 0.05,
      "exchanged_from": null,
      "exchanged_for": null,
      "true_up": null,
      "discount_rate": 0.28,
      "effective_rate": null
    }
  ],
  "credits": [],
  "refunds": [],
  "tax": [],
  "marketplace_subscriptions": [],
  "support": null,
  "billing_periods": [
    {
      "billing_period": "2024-01",
      "start": "2024-01-30T06:00:00Z",
      "end": "2024-02-01T00:00:00Z",
      "billed_by_line_item_type": {
        "EdpDiscount": -0.6284778,
        "SavingsPlanCoveredUsage": 2.8472222,
        "SavingsPlanNegation": -2.8472222,
        "SavingsPlanRecurringFee": 2.1,
        "Usage": 37.4234079
      },
      "billed_invoice": 38.8949301,
      "savings_plans": {
        "commitment_usd": 2.1,
        "used_usd": 2.05,
        "utilization_pct": 97.61904761904762,
        "covered_on_demand_cost": 2.8472222222222223,
        "coverage_pct": 32.463143214936245
      },
      "reserved_instances": {
        "reserved_normalized_unit_hours": 0.0,
        "used_normalized_unit_hours": 0.0,
        "utilization_pct": null,
        "covered_on_demand_cost": 0.0,
        "dynamodb_reserved_capacity_unit_hours": 0.0,
        "dynamodb_used_capacity_unit_hours": 0.0,
        "dynamodb_utilization_pct": null,
        "coverage_pct": 0.0
      },
      "eligible_on_demand_cost": 8.770630136986302
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `schema_version` | Always `1` |
| `currency` | Always `"USD"` |
| `discount` | The resolved discount policy, or `null`; `exempt_line_item_types` is the list CURGen never discounts |
| `commitments` | Every commitment in the ledger at the end of the run, sorted by `start` then `commitment_id` |
| `credits`, `refunds`, `tax` | The resolved entries in declaration order: `ResolvedCredit`, `ResolvedRefund` and `ResolvedTax` fields, with dates as `YYYY-MM-DD`, timestamps in UTC `Z` form and filter sets sorted or `null` |
| `marketplace_subscriptions` | The resolved subscriptions in declaration order: `agreement_id`, `name`, `product_name`, `seller`, `product_code`, `account_id`, `region`, `pricing`, `fee`, `usage_type`, `start_time`, `end_time`, `tags` |
| `support` | The resolved support policy, or `null`: `plan`, `billing_account`, `include_marketplace`, `include_credits`, sorted `scope_accounts`, and the plan `schedule` (`minimum_fee`, `aggregated`, `product_code`, `product_name` and every tier's `lower`, `upper`, `rate`) |
| `billing_periods` | One entry per CUR billing period, in calendar order |

A commitment entry shares one key set for both kinds, with `null` where a key does not apply. `kind` is `savings_plan` or `reserved_instance`. `purchased_during_run` is `true` for a commitment that is not a baseline commitment. `service`, `region`, `availability_zone`, `instance_type`, `instance_type_family`, `operating_system`, `tenancy`, `engine`, `deployment_option`, `scope`, `count` and `hourly_commitment` are the kind's scope attributes; `offering_type` is set on Savings Plans and `offering_class` on Reserved Instances. `upfront_amount` and `recurring_hourly_amount` are the gross values the commitment pricing resolves, matching the CUR fee rows before any discount: the whole-term upfront fee (multiplied by `count` for a reservation) and the hourly recurring fee. For a reservation that came out of an exchange, `upfront_amount` is prorated to the hours left, `exchanged_from` lists the commitment IDs it replaced and `true_up` is what the exchange charged; `exchanged_for` on a replaced reservation is the ID of the new one. All three are `null` otherwise. `discount_rate` and `effective_rate` echo the scenario's declared overrides, or `null`.

Each entry in `billing_periods`:

| Field | Meaning |
|---|---|
| `billing_period` | `YYYY-MM` |
| `start`, `end` | The simulated part of the month, clamped to the run window, UTC with `Z` |
| `billed_by_line_item_type` | Sum of `line_item_unblended_cost` per `line_item_line_item_type` over the final CUR 2.0 rows of the period, keys sorted; `null` when the run wrote no CUR 2.0 files |
| `billed_invoice` | Sum of `line_item_unblended_cost` over all line types in the final CUR 2.0 rows; the invoice total; `null` when the run wrote no CUR 2.0 files |
| `savings_plans` | `commitment_usd` (Σ hourly commitments over the period), `used_usd` (commitment spent), `utilization_pct` (`used_usd / commitment_usd × 100`), `covered_on_demand_cost` (public On-Demand cost the plans covered), `coverage_pct` (`covered_on_demand_cost / eligible_on_demand_cost × 100`) |
| `reserved_instances` | `reserved_normalized_unit_hours`, `used_normalized_unit_hours`, `utilization_pct` (`used / reserved × 100`), `covered_on_demand_cost`, `coverage_pct` (`covered_on_demand_cost / eligible_on_demand_cost × 100`). DynamoDB reserved capacity is counted in capacity units, so it has its own `dynamodb_reserved_capacity_unit_hours`, `dynamodb_used_capacity_unit_hours` and `dynamodb_utilization_pct` and is left out of the first three |
| `eligible_on_demand_cost` | The coverage denominator: the commitment engine's `total_on_demand_cost` summed over the period, excluding Marketplace |

Every percentage is a ratio of the period's sums, never a mean of hourly percentages, and is `null` when its denominator is zero. From the final CUR 2.0 files, a period's invoice totals include every line-item type — usage, commitment fees, Marketplace, discounts and the `Credit`, `Refund` and `Tax` adjustments and support fee — and for a restated bill they read the latest pointer's final execution. `billed_by_line_item_type` keys are the period's line-item types; `billed_invoice` is their sum. Those two sums are rounded to seven decimal places so hourly and daily CUR layouts produce the same document.

### Anomalies (`anomalies.json`)

When ground truth is enabled and the scenario defines `anomalies`, `GroundTruthObserver.finalize()` writes `ground_truth/anomalies.json`. Otherwise none is written. With `--no-ground-truth` or `output.ground_truth_enabled: false` no observer runs, so the file is not written. The JSONL stream is unchanged.

**Path Pattern**
```
ground_truth/anomalies.json
```

**File Format**
- **Format:** JSON (UTF-8, two-space indent)
- **Compression:** None

The top-level document is a JSON array in declaration order, one object per declared anomaly. Every `observed` key is always present; inapplicable values are `null` or `[]`.

One entry from `scenarios/archetypes/saas_startup.yaml`:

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

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Anomaly name from the scenario |
| `day` | integer | 0-indexed simulation day |
| `hour` | integer | Hour of day (0–23); the absolute hour is `day * 24 + hour` |
| `sim_hour` | integer | Absolute simulation hour, `day * 24 + hour` |
| `description` | string | Human-readable anomaly description |
| `severity` | string | `low`, `medium`, `high` or `critical` |
| `expected_detection` | object or absent | Present only when the scenario declares it. Its fields are the declared annotation, not measured values |
| `expected_detection.cost_delta_per_hour` | number | Expected hourly cost change in USD/hour declared by the scenario author |
| `expected_detection.explanation` | string | Expected explanation |
| `expected_detection.affected_service` | string or null | Primary affected service |
| `expected_detection.affected_team` | string or null | Primary affected team |
| `observed` | object | What actually happened in the run; added in spec 3.24 |

Each field of `observed`:

| Field | Type | Meaning |
|---|---|---|
| `status` | string | `fired`, `not_fired` or `unattributed` (see below) |
| `events_scheduled` | integer | Number of scripted events the anomaly compiled into |
| `events_executed` | integer | Number of those events dispatched during the run |
| `zero_match_events` | integer | Number of the anomaly's events whose selector matched nothing |
| `refused_actions` | integer | Number of selected resources the action declined to change |
| `first_change_at` | string or null | Earliest attributed non-zero cost change, ISO 8601 UTC with `Z`; `null` when not fired |
| `cost_delta_per_hour` | number or null | Sum of the anomaly's attributed hourly list-price cost changes in USD/hour; `null` when not fired |
| `one_time_cost` | number | The [one-time charges](#record-types) the anomaly's events caused; absent when there are none. They are not part of `cost_delta_per_hour` |
| `ended_at` | string or null | ISO 8601 UTC with `Z` when every resource the anomaly made more expensive is back to its earlier cost or gone; `null` when that has not happened by the end of the run, or the anomaly raised no cost |
| `resource_ids` | array of strings | Sorted resource IDs attributed to the anomaly; `[]` when none |
| `product_codes` | array of strings | Sorted CUR 2.0 `line_item_product_code` values of the attributed resources; `[]` when none |
| `services` | array of strings | Sorted CURGen short service names of the attributed resources; `[]` when none |
| `account_ids` | array of strings | Sorted account IDs of the attributed resources; `[]` when none |

**Status semantics.** `fired` means at least one attributed resource state change changed the hourly list cost by a non-zero amount; the timing, cost and attribution fields are then populated. `not_fired` means the anomaly's events were scheduled but produced no attributed non-zero cost change (for example a selector matched nothing or the action was refused); `first_change_at`, `cost_delta_per_hour` and `ended_at` are `null`, the attribution lists name any resources its events touched, and the event counters explain what happened. `unattributed` means the anomaly has no events, or only commitment-ledger actions (`purchase_reserved_instance`, `purchase_savings_plan`, `exchange_reservation`, `expire_commitment`), so no resource-level state change can be attributed to it; a commitment expiry still changes the bill, so `curgen score` treats `unattributed` anomalies as eligible and matches an optional finding service against `expected_detection.affected_service`.

**Product codes and services.** `product_codes` holds CUR 2.0 `line_item_product_code` values and `services` holds CURGen short names. Both are kept because they are not interchangeable: a NAT Gateway bills under `AmazonEC2` while its short service name is `nat_gateway`, and EBS also bills under `AmazonEC2`. `curgen score` accepts either spelling case-insensitively. All list fields are sorted ascending. Observed timestamps are ISO 8601 UTC with a trailing `Z`, or `null`. `cost_delta_per_hour` is a list-price sum, not a net or billed amount.

### Service-Specific Fields

State-change and tag-change records for non-EC2 resources carry **additional fields describing
the priced attributes**, so a consumer can tell *what* changed without cross-referencing CUR:

| Service | Extra fields |
|---------|--------------|
| EC2 capacity reservation | `instance_type`, `instance_count`, `used_count` |
| ELB | `lb_type`, `scheme` |
| EBS | `volume_type`, `size_gb` |
| EBS snapshot | `source_volume_id`, `source_volume_deleted`, `storage_tier`, `standard_tier_gb`, `archive_tier_gb`, and `retrieved_gb` or `early_delete_gb_hours` when one is billed |
| Lambda | `function_name`, `runtime`, `memory_mb` |
| DynamoDB | `table_name`, `billing_mode`, `table_class`, `read_capacity_units`, `write_capacity_units` |
| RDS | `db_instance_identifier`, `db_instance_class`, `engine`, `multi_az` |
| Public IPv4 address | `address_status` |
| Interface endpoint | `endpoint_service`, `availability_zone_count`, `gb_per_hour` |
| Transit Gateway attachment | `transit_gateway_id`, `gb_per_hour` |
| Aurora cluster | `db_cluster_identifier`, `engine`, `storage_type`, `storage_gb`, `monthly_io_requests`, `backup_storage_gb` |
| Aurora instance | `db_cluster_identifier`, `db_instance_identifier`, `db_instance_class`, `engine`, `instance_role`, `storage_type`, and `average_acu` for Serverless v2 |
| Inter-region data transfer | `transfer_type`, `from_region_code`, `to_region_code`, `gb_per_hour` |
| Bedrock | `iam_principal`, on `state_change` records of an endpoint that declares one. A change of caller alone has `cost_delta` 0 |

An inter-region flow has one `data_transfer` resource per side, so its records give GB and dollars
by transfer type: `gb_per_hour` is the hourly volume from that record on, and `cost_delta` is its
change in cost, always 0 for `InterRegion Inbound`. A new record is written whenever the volume
changes, and one with `new_state` `terminated` ends the flow. `from_region_code` is the region the
data leaves on both sides. Inter-AZ records do not carry these fields.

The EC2 record above is not the general shape — **parse defensively** and treat any field
outside the common envelope as optional.

---

## 3. Manifest

### Path
```
manifest.json
```

### Schema

Generated by `FluxDirector._generate_manifest()` (`src/curgen/director/core.py`). This is every field actually written — earlier drafts of this spec listed `format_version`, `output_config`, and `accounts` fields that do not exist in the current implementation; don't rely on them.

```json
{
  "scenario_path": "scenarios/teaching/cost_change_detection.yaml",
  "seed": 12345,
  "version": "0.10.0",
  "start_time": "2024-01-01T00:00:00Z",
  "end_time": "2024-01-08T00:00:00Z",
  "duration_hours": 168,
  "total_resources_created": 42,
  "total_events_executed": 156,
  "output": {
    "ground_truth_enabled": true,
    "cur": {
      "aggregation_enabled": false,
      "hourly_window_days": 7,
      "compression": "zstd"
    },
    "focus_enabled": false,
    "focus_versions": [],
    "focus_granularity": null,
    "focus_files": []
  },
  "expected_cost_changes": [
    {
      "hour": 12,
      "action": "launch_instances",
      "expected_delta_source": "ground_truth/*.jsonl"
    }
  ],
  "diagnostics": {
    "zero_match_events": [],
    "refused_actions": [],
    "ignored_fields": [],
    "event_warnings": [],
    "pricing_fallbacks": []
  }
}
```

| Field | Type | Description |
|-------|------|-------------|
| `scenario_path` | string | Path to source scenario YAML. **Empty string (`""`) on `curgen run`** — the CLI does not currently pass it through; populated when `FluxDirector` is constructed directly |
| `seed` | integer | Random seed for reproduction |
| `version` | string | CURGen version (`curgen.__version__`) |
| `start_time` | ISO 8601 | Simulation start |
| `end_time` | ISO 8601 | Simulation end |
| `duration_hours` | integer | Total hours simulated |
| `total_resources_created` | integer | Count of resources created |
| `total_events_executed` | integer | Count of scripted events |
| `output` | object | Effective output configuration after CLI overrides; additive in spec 3.15. Subfields below |
| `output.ground_truth_enabled` | boolean | Whether the run wrote `ground_truth/` |
| `output.cur.aggregation_enabled` | boolean | Whether CUR 2.0 rolled usage older than `hourly_window_days` up to daily rows (`--fidelity`) |
| `output.cur.hourly_window_days` | integer | Days of hourly detail kept before aggregation |
| `output.cur.granularity` | string | Present **only when** the run used daily granularity: `"daily"`. Omitted for the default hourly run |
| `output.cur.compression` | string | Parquet codec used for the CUR 2.0 data files |
| `output.cur.restated_bill` | object | Present **only when** the restated bill option is enabled; absent when disabled, so the default manifest bytes are unchanged. Subfields below |
| `output.cur.restated_bill.enabled` | boolean | Always `true` when the object is present (`output.cur.restated_bill.enabled` or `--restated-bill`) |
| `output.cur.restated_bill.snapshot_interval_hours` | integer | Effective hours between snapshots (default `24`) |
| `output.cur.restated_bill.late_arrival_lag_hours` | integer | Effective base late-arrival lag in hours (default `6`) |
| `output.cur.restated_bill.service_lag_hours` | object | Per-product-code lag overrides in hours, keys sorted; `{}` by default |
| `output.cur.restated_bill.post_close_days` | integer | Effective days after period close for the final snapshot (default `3`) |
| `output.focus_enabled` | boolean | Whether the run wrote FOCUS output |
| `output.focus.compression` | string | Parquet codec used for the FOCUS data files. The `output.focus` object is present **only when** the run wrote FOCUS output |
| `output.focus_versions` | array | FOCUS spec versions written, in canonical order (oldest first); empty when FOCUS is off, even though the scenario config may still name `["1.5"]` |
| `output.focus_granularity` | string or null | Effective FOCUS row granularity, `hourly` or `daily`; `null` when FOCUS is off, even though the scenario config still carries its default |
| `output.split_cost_allocation` | boolean | Whether CUR 2.0 output carried split cost allocation rows (`--split-cost-allocation`); `false` unless the scenario or the flag turned it on |
| `output.focus_files` | array | Run-relative POSIX paths of the FOCUS Parquet files written, sorted; empty when FOCUS is off |
| `expected_cost_changes` | array | One entry per scripted event (`hour`, `action`, `expected_delta_source`) |
| `diagnostics` | object | `zero_match_events` (scripted events whose selector matched nothing), `refused_actions` (one `{hour, action, selector, resource_id, resource_type, state}` per selected resource the action declined to change), `ignored_fields` (one `{location, field}` per declared scripted-event, baseline-resource, waste or scenario field that is never read, in scenario order), `event_warnings` (one `{hour, action, reason}` per scripted event that silently did nothing or did something suspect), and `pricing_fallbacks` (`[service, region, key]` lookups that fell back to a default price). Any is non-empty when the run silently degraded; `curgen run --strict` exits `3` if any is |

`output` records the **effective** values — what the run actually used after CLI overrides such as
`--no-ground-truth`, `--fidelity`, `--cur-granularity`, `--focus`, `--focus-granularity`, `--split-cost-allocation` and
`--restated-bill` — not the scenario file's raw settings. `--restated-bill` / `--no-restated-bill`
override only `output.cur.restated_bill.enabled`; the other restated-bill knobs
(`snapshot_interval_hours`, `late_arrival_lag_hours`, `service_lag_hours`, `post_close_days`) are
scenario-only. The `output.cur.restated_bill` object is omitted entirely when the option is off,
so the default manifest stays byte-identical. It is additive: no existing field was renamed or
removed, so consumers that ignore it are unaffected. Use `focus_versions`, `focus_granularity` and
`focus_files` instead of globbing `focus/data/BILLING_PERIOD=*/*.parquet` to discover FOCUS output.

The manifest carries no per-event cost. It is not exactly computable per event — see [Limitations](limitations.md#correctness-and-reproducibility) — so per-transition deltas live only in `ground_truth/*.jsonl` (§2), which `expected_delta_source` points to.

`diagnostics` is the field to check before trusting a run. A non-empty
`pricing_fallbacks` means some rows were billed at a default rather than a real published rate —
see the [pricing notes](limitations.md#pricing) under Limitations. `ignored_fields` lists inputs
that had no effect, and `event_warnings` lists scripted events that quietly skipped or looked
suspect; both are also logged on stderr, deduplicated per action/service and field for ignored
fields.

---

## Timestamp Formats

CURGen has one time zone rule: **it reads UTC and writes UTC**. This section is the definition.

**Inputs**

- A scenario time with no zone is UTC. A time with an offset is converted to UTC, so
  `2024-02-01T01:30:00+05:30` and `2024-01-31T20:00:00` describe the same run.
- Dates are UTC days: credit `start` and `expires`, refund `date` and the CLI's `--start`. A time with an offset
  given for a date field is converted to UTC too, and is rejected unless it lands on UTC midnight.
- `patterns` schedules, `demand.business_hours_utc` (used only with `cadence.profile: none`),
  and the per-day rules outside the demand curve (Spot prices, seasonality, tag activation) use
  the UTC clock and calendar. The demand curve's weekday/weekend rule and noise draw use the
  local date under the default `business` cadence.
- The one local zone is [`demand.cadence.timezone`](scenarios.md#the-business-cadence)
  (`America/New_York` by default). It affects only *when* usage happens under the `business`
  cadence. All output stays UTC.

**Outputs**

Every timestamp is UTC, whatever the machine's time zone: CUR 2.0 writes the UTC wall-clock value
in a timestamp without time zone, while FOCUS tags its timestamps as UTC. Date-only values stay
`YYYY-MM-DD`.

| Location | Format | Example |
|----------|--------|---------|
| CUR 2.0 Parquet columns | Timestamp without time zone, UTC wall-clock (INT64 microseconds) | `2024-01-15 00:00:00` |
| FOCUS Parquet columns | Timestamp with time zone UTC | `2024-01-15 00:00:00+00:00` |
| CUR 2.0 and FOCUS strings and manifests | ISO 8601 UTC with Z | `2024-01-15T00:00:00Z` |
| `manifest.json` times | ISO 8601 UTC with Z | `2024-01-01T00:00:00Z` |
| Ground truth (every `.jsonl` record and `.json` document) | ISO 8601 UTC with Z, or null | `2024-01-15T12:00:00Z` |
| Date-only values (ground truth `period`, credit `start`) | `YYYY-MM-DD` | `2024-01-15` |

Before spec 3.32, `manifest.json`, ground truth records and `tag_truth.json` `activation` had no
`Z`. Read such a value as UTC; `curgen score` does.

**DuckDB** displays timestamps with a time zone in the machine's local zone, so a row near midnight
can appear on another day or month. This applies to FOCUS's timezone-tagged Parquet columns and to
ground truth read with `read_json_auto`; CUR 2.0's timezone-naive columns display as written. Set
the session to UTC first (`curgen query` already does):

```sql
SET TimeZone='UTC';
```

---

## Scale Characteristics

Measured sizes, run times and memory are on the [benchmarks](benchmarks.md) page.

The default zstd codec cuts CUR 2.0 Parquet size by roughly 90% versus an equivalent uncompressed CSV at the same row count — that gain is zstd's, not Parquet's; snappy is a compatibility choice with a much smaller size gain ([measurement](benchmarks.md#snappy-vs-zstd-measured-2026-12-10)). Daily aggregation (§Daily aggregation) shrinks it further. On `scale/10k_resources` it takes rows from 1,577,000 to 679,000 and the file from 10.1 to 4.4 MB.

---

## Validation Checklist

A valid CURGen output directory must have:

- [ ] `manifest.json` exists and is valid JSON
- [ ] `cur2/` has the default layout — `cur2/data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.<codec>.parquet` exists and is valid Parquet for every calendar month the run overlaps, where `<codec>` is the run's `output.cur.compression` (default `zstd`), with a matching `cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json` (the only CUR output; always present) — or, when the restated bill is enabled, the alternate create-new layout: there is **no** bare data file at the default path above, each execution folder `cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/` holds its valid `curgen-cur2-00001.<codec>.parquet` with a matching manifest under `cur2/metadata/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-Manifest.json`, and the latest pointer at the old manifest path `cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json` points at the final execution's files
- [ ] `ground_truth/ground_truth_*.jsonl` exists (always present); `ground_truth/anomalies.json` if the scenario defines `anomalies`, with an `observed` object on every entry whose `status` is `fired`, `not_fired` or `unattributed`, sorted list fields, and UTC `Z` or null timestamps; `ground_truth/tag_truth.json` when the scenario declares `tagging_policy`; `ground_truth/contract_truth.json` when the run has a discount, credits, refunds, tax, support, Marketplace subscriptions or a commitment
- [ ] when `output.focus_enabled` is `true` in `manifest.json`, `focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v<version>.<codec>.parquet` exists and is valid Parquet for every calendar month the run overlaps and every version in `output.focus_versions`, where `<version>` is written with an underscore (`1_5`) and `<codec>` is the run's `output.focus.compression` (default `zstd`), with a matching `focus/metadata/BILLING_PERIOD=YYYY-MM/curgen-focus-Manifest-v<version>.json`
- [ ] each CUR data file conforms to `schemas/cur2_columns.json` (131 columns, alphabetical order, with its pinned types, nullability and map conventions)

---

## External Consumers

CURGen output is designed to conform to standard AWS formats. External consumers (such as mock AWS servers or analysis tools) should rely on this specification as the contract for understanding CURGen output structure and contents.
