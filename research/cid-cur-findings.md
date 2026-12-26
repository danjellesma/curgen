# What the CID / CUR sample research tells us about CURGen

**Date:** 2026-12-26. **CURGen:** 0.9.0 at `559ae56`. **Input:** *AWS CID - CUR Schema & Sample Data Inventory* (2026-12-25).

> **Status, 2026-12-26:** P0 is done and unreleased, except DynamoDB and load balancer resource
> IDs, which need a real CUR 2.0 row to confirm. The findings below describe 0.9.0 before the fix.
> Item 6, the CID compatibility test, is also done. It exposed two more wrong values, now fixed:
> `resource_tags` names were not normalized, and GPU instances had no `gpu` attribute.

## Summary

CURGen's CUR 2.0 **columns** are right. Many of the **values inside them** are not what AWS writes,
and tools match on those values. AWS's own dashboard SQL, translated to DuckDB, runs on our output
but leaves key columns blank and some views empty. Costs are not affected: the totals and amortization reconcile.

The most serious problems:

1. The `product` map uses camelCase keys. AWS uses snake_case.
2. Many usage types and operations are not spelled the way AWS spells them.
3. `identity_line_item_id` is unique on every row. In the real sample it repeats every hour.
4. Split cost rows lack the operation codes AWS's container dashboard looks for.
5. FOCUS output is 1.4 and 1.5 only. AWS exports 1.0 and 1.2.

Fix the values first, then add AWS's dashboard SQL as a permanent test. New features come after that.

## How this was checked

| Check | Evidence used |
|---|---|
| Schema | The 141 CID export columns against `schemas/cur2_columns.json` |
| Real rows | The 334,911 rows of the 2018 AWS workshop CUR (hashes match the research) against CURGen runs |
| AWS's SQL | 13 CID Athena views, translated to DuckDB, run on CURGen presets and teaching scenarios |
| Spellings | Our usage type, operation, unit and product family against AWS's public us-east-1 price list |
| Definitions | AWS's CUR 2.0 and Data Exports documentation |

Confidence labels: **Confirmed** means AWS data, a price list or AWS SQL contradicts us directly.
**Likely** means the evidence is indirect, or comes only from the 2018 legacy format.

Limits: there are no real CUR 2.0 rows to compare with. The 2018 sample is a small sandbox account
that predates Savings Plans, so its proportions are not a target. The price-list check did not cover
EC2 instances, CloudFront or Bedrock Marketplace models.

## Where our assumptions are wrong

### 1. `product` map keys (Confirmed, highest impact)

We write `instanceType`, `regionCode`, `volumeType`. CID's CUR 2.0 views read `product['region']`,
`product['product_name']`, `product['instance_type_family']`, `product['volume_api_name']`. AWS's
documented keys, such as `inference_type`, are snake_case too. Source: `_PRODUCT_MAP_FIELDS` in
`src/curgen/observers/cur2.py`.

There are three separate faults:

- **Spelling:** camelCase instead of snake_case.
- **Missing keys:** `region`, `product_name`, `operating_system`, `database_engine`, `tenancy`,
  `physical_processor`, `current_generation`, `group` and `volume_type` are absent.
  (`product_name` exists for Marketplace only.)
- **Extra keys (Likely):** we repeat attributes that have their own column, such as `sku` and
  `usagetype`. AWS describes the map as holding legacy columns that are *not* in the static schema.

Effect on `data-platform`: `summary_view` has no region, product name, platform or instance family
on any row. The EBS view returns **0 rows**. After I renamed and filled six keys in a test query, it
returned 26 rows and S3 Standard storage cost appeared.

### 2. Usage types (Confirmed)

| Service | CURGen | AWS price list |
|---|---|---|
| RDS | `InstanceUsage:db.r6g.2xlarge` | `InstanceUsage:db.r6g.2xl` |
| OpenSearch | `ESInstance:r6g.2xlarge.search` | `ESInstance:r6g.2xlarge` |
| Network Load Balancer | `NLCUUsage` | `LCUUsage`, operation `LoadBalancing:Network` |
| EKS cluster, us-east-1 | `AmazonEKS-Hours:perCluster` | `USE1-AmazonEKS-Hours:perCluster` |
| Fargate, us-east-1 | `Fargate-GB-Hours` | `USE1-Fargate-GB-Hours` |

- 265 of the 356 RDS classes in our snapshot are affected. AWS is inconsistent (`db.r4.8xlarge` is
  spelled in full), so take the spelling from the price list, not from a rule.
- In the `enterprise` preset, usage types missing from the price list carry $247,000 of the $772,000
  us-east-1 spend I could check (32%).
- `docs/limitations.md` lists the services with a us-east-1 prefix and omits EKS and Fargate.

### 3. Operations (Confirmed unless marked)

| Service | CURGen | AWS |
|---|---|---|
| RDS | `CreateDBInstance` | `CreateDBInstance:0016` and similar, one code per engine |
| ElastiCache | `CreateCacheCluster` | `CreateCacheCluster:0001`, `:0002` or `:Valkey` |
| DynamoDB | `CreateTable` | `CommittedThroughput`, `PayPerRequestThroughput` |
| OpenSearch | `CreateDomain` | `ESDomain` |
| Redshift | `CreateCluster` | `RunComputeNode:0001` |
| Load balancers | `CreateLoadBalancer` | `LoadBalancing:Application` and similar |
| API Gateway HTTP APIs | `ApiGatewayRequest` | `ApiGatewayHttpApi` |
| EBS | `CreateVolume` | `CreateVolume-Gp2` in real rows; `-Gp3` is Likely |
| EKS and ECS split rows | `RunInstances` | `EKSPod-EC2`, `ECSTask-EC2` |
| ECS on Fargate | `RunTask` | `FargateTask` |

Two effects are visible in AWS's SQL:

- CID's KPI view reports **zero DynamoDB spend**.
- CID excludes split rows by operation. None of ours match, so the 719,652 split rows in the
  `kubernetes` preset stay in and inflate usage quantity. Cost is unaffected because they cost $0.

### 4. `identity_line_item_id` (Confirmed for legacy CUR, Likely for 2.0)

We number rows `2026-10-000000001` upward, so every row is unique, and the spec says this matches AWS.
In the real sample 334,911 rows share **3,548 IDs**. An ID stays with one resource, usage type and
operation, and only the ID **plus** `identity_time_interval` is unique.

A tool that deduplicates on the ID alone passes on our data and would drop about 99% of the rows in
the real sample. This is exactly the bug a test fixture should catch.

### 5. Discounts mix two export modes (Confirmed from our pinned schema)

The `discount` column's description says discounts appear *either* in that column *or*, with manual
discount compatibility on, as separate line items. We do both on the same charge. Net columns still
reconcile, but no single AWS setting is documented to produce this shape. It needs a mode switch.

### 6. FOCUS versions (Confirmed)

AWS Data Exports lists `FOCUS_1_0_AWS` and `FOCUS_1_2_AWS`, and CID uses 1.2. We write 1.4 and 1.5,
which suit forward-looking tools but match no file an AWS customer can export today.

### 7. Smaller value errors

| Item | CURGen | AWS | Confidence |
|---|---|---|---|
| KMS product code | `AWSKMS` | `awskms` | Confirmed |
| Transfer `product_servicecode` | `AmazonEC2` | `AWSDataTransfer` | Confirmed |
| S3 resource ID | `arn:aws:s3:::bucket` | `bucket` | Confirmed (2018) |
| KMS and Secrets Manager units | `Hrs` | `Keys`, `Secrets` | Confirmed |
| DynamoDB storage unit | `GB-Hrs` | `GB-Mo` | Confirmed |
| Lambda duration unit | `GB-Second` | `Lambda-GB-Second` | Confirmed |
| Product families | `Database`, `Cache`, `Lambda` | `Database Instance`, `Cache Instance`, `Serverless` | Confirmed |
| `RIFee` rate | `0.0000000000` beside a non-zero cost | The hourly rate, e.g. `0.0260000000` | Confirmed |
| `RIFee` operation and normalized usage | Blank, null | Both filled | Confirmed (2018) |
| Normalization factor on uncovered EC2 and RDS usage | Null | Filled | Confirmed (2018) |
| DynamoDB and load balancer resource IDs | A UUID, `elb-…` | Probably ARNs | Likely; not in the sample |

### 8. Our data is too clean

| Share of rows | 2018 sample | `enterprise` preset |
|---|---:|---:|
| Zero cost | 59% | 0% |
| No resource ID | 16% | 0% |
| Product service code `AWSDataTransfer` | 34% | 0% |
| Description mentions "free" | 25% | 0% |

Do not copy these ratios from a sandbox account. The lesson is that free-tier rows, free inbound
transfer, API calls with no resource and $0 `EBSOptimized` rows exist in real bills and did not
appear in the presets I ran (`enterprise`, `data-platform`, `serverless`).

## What we got right

- All 127 non-`cost_analytics` columns CID selects are in our schema.
- Amortized cost computed with CID's formulas works on our RI and Savings Plan rows, with no nulls.
- `ri_sp_mapping`, `account_map`, `ec2_running_cost` and the Savings Plan eligibility view run
  unmodified apart from SQL dialect.
- Tag key prefixes (`user_`, `aws_eks_…`) and split cost **usage types** match CID's container SQL.
- The Spot `:SVnnn` operation suffix appears in the real rows.

## Corrections to the research

- **"141 columns" is CID's selection, not all of CUR 2.0.** It omits `line_item_user_identifier` and
  three `capacity_reservation_*` columns that we carry. The combined total is 145.
- **AWS does document CUR 2.0 columns**, in the Data Exports guide. The gap applies to the CID docs only.
- **Null or blank is still open.** The 2018 files use empty strings and `0.0`, never null. We use
  null. CID's newer views guard against null, which suggests CUR 2.0 has them. Do not change this
  without a real CUR 2.0 file.
- The companion CSV and JSON files were not attached. I rebuilt what I needed from the sources.

## Prioritized suggestions

Size: S is a contained change, M touches several services or golden files, L is a feature.

### P0: make the values match AWS

| # | Change | Size | Why |
|---|---|---|---|
| 1 | Rename `product` map keys, add the missing ones, drop the duplicates | M | Breaks every CID view today |
| 2 | Take usage types, operations, units and families from the price list at import time | M/L | Fixes sections 2, 3 and part of 7, and stops them drifting |
| 3 | Set `EKSPod-EC2`, `ECSTask-EC2` and `FargateTask` | S | Makes the container feature usable with AWS's dashboard |
| 4 | Make `identity_line_item_id` stable per charge; document the two-part key | M | Our fixture currently hides a real bug |
| 5 | Fix the remaining section 7 items | S | Small and well evidenced |

These change output that users may already query, so ship them together in one release with a
migration table in the changelog. Golden files and `OUTPUT_FORMAT_SPEC.md` will change.

### P1: prove it, then extend it

| # | Change | Size | Why |
|---|---|---|---|
| 6 | **CID compatibility test in CI:** run AWS's views on a small run and fail on empty columns | M | Would have caught most of the above. The CID repo is MIT-0, so its SQL can be included |
| 7 | **`cost_analytics_*` columns (14)**, opt-in | M | New, on by default in CID, and AWS defines each one. We already hold the inputs |
| 8 | **FOCUS 1.2 with AWS's `x_` columns** | L | The version AWS customers actually receive |
| 9 | **`line_item_iam_principal`** for Bedrock | M | Per-user AI cost is new, and `ai-app` already has the usage. Part of #26 |
| 10 | Discount mode switch: map or line items | S/M | Section 5 |
| 11 | Opt-in "billing noise": free tier, free transfer, rows with no resource | M | Section 8. Keep off by default because it adds rows |

After 6 passes, "works with AWS's Cloud Intelligence Dashboards" becomes a claim we can support. The
research found no public CUR 2.0 sample rows at all, so a tested sample is a real gap to fill.

### P2: worth having

| # | Change | Size | Why |
|---|---|---|---|
| 12 | Publish a small ready-made CUR 2.0 sample with each release | S | Fills that gap for people who will not install a tool first |
| 13 | Legacy CUR 1.0 output | L | CID still supports it and publishes the mapping. Wait for a request |
| 14 | `cost_category` declared by scenario | M | Commonly used for allocation. Part of #26 |
| 15 | EBS snapshots; S3 storage classes and request operations | M | CID's snapshot view is empty and most S3 columns are zero in the runs I made |
| 16 | Column selection per export, varying by month | S/M | Real exports differ by configuration, and the sample drifts from 120 to 126 columns |

### Not recommended

- **Bundling the 2018 rows.** They contain real account IDs and employee role names, and are
  outdated. Use them for private comparison only.
- **Copying its proportions** into presets. It is one small sandbox account.
- **Cost Optimization Hub output.** It is savings advice, and CURGen records facts only.
- **The 12-column community CSV.** It is invented data and teaches us nothing.

## Decisions needed

1. **Decided:** P0 is a clean break in one release, with no old spellings kept.
2. Can anyone supply a few redacted rows from a real CUR 2.0 export? That would settle null or blank,
   the ID format, the exact map contents and the resource ID formats.

## Sources

- [CID framework](https://github.com/aws-solutions-library-samples/cloud-intelligence-dashboards-framework) at `f64aeb7`, [data collection](https://github.com/aws-solutions-library-samples/cloud-intelligence-dashboards-data-collection) at `43a3890`
- [2018 workshop CUR files](https://github.com/awslabs/aws-well-architected-labs/tree/main/static/Cost/200_4_Cost_and_Usage_Analysis/Code)
- AWS price list, us-east-1, downloaded 2026-12-26 from `pricing.us-east-1.amazonaws.com`
- [CUR 2.0 table](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-cur2.html), [product columns](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-cur2-product.html), [cost analytics columns](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-cur2-cost-analytics.html), [Data Exports tables](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-table-dictionary.html)
