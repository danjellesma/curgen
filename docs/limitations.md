# Limitations

If you are validating billing logic, these are the places where CURGen's output will differ from a
real CUR.

## What is simulated

CURGen simulates 21 AWS services: EC2, EBS, ELB, Lambda, DynamoDB, EKS, ECS, ElastiCache, Redshift,
OpenSearch, RDS, S3, SNS, SQS, NAT Gateway, CloudFront, CloudWatch Logs, KMS, API Gateway,
Secrets Manager, and Amazon Bedrock.

Lifecycle depth varies by service. [Actions](reference/actions.md) lists what each one supports.

## Cost model

- **Reserved Instances and Savings Plans are modelled across compute, database and analytics.**
  EC2, RDS (including Multi-AZ 2x normalization), ElastiCache (Redis and Memcached), OpenSearch
  and Redshift RIs plus Compute and EC2 Instance Savings Plans appear in CUR 2.0, FOCUS v1.4
  (55 of its 65 columns) and ground truth, including cross-account sharing, expiry, EC2 OS and
  tenancy matching, and daily aggregation. **Not modelled:** EDP/private discounts
  (`net != non-net`), convertible RI exchanges, capacity reservations, split cost allocation,
  DynamoDB reserved capacity, EC2 Spot, credits, refunds, tax and Marketplace line items.
- **`line_item_line_item_type` is `Usage` for on-demand usage, plus the commitment line-item
  types.** That covers `Fee`, `RIFee`, `DiscountedUsage` and the `SavingsPlan*` rows.
- **Usage types are region-prefixed.** Outside us-east-1, `line_item_usage_type` carries the
  AWS region code (`USW2-BoxUsage:...`, `EU-Requests-Tier1`, `APS1-NatGateway-Hours`);
  us-east-1 is unprefixed except API Gateway and Secrets Manager (`USE1-`) and KMS (the full
  region name, `us-east-1-KMS-Keys`). CloudFront remains unprefixed until its edge-geography
  mapping lands. The remaining differences are CloudFront geography and the RDS Multi-AZ
  spellings.
- **Some columns are out of scope, not merely null.** The remaining always-null columns are the
  `discount_*` family, the `split_line_item_*` columns (split cost allocation), the
  `capacity_reservation_*` columns, `line_item_tax_type`, `line_item_user_identifier`,
  `line_item_iam_principal`, `cost_category`, `product_comment`, the `product_fee_*` family and
  the `product_from_*`/`product_to_*` families. `line_item_line_item_description` is populated
  only on commitment rows. `schemas/cur2_columns.json` marks those columns `in_scope: false`; the
  [schema reference](reference/schema.md) lists what is in scope.
- **Tag maps use the CUR 2.0 key prefixes.** `resource_tags` keys are `user_`-prefixed (for
  example `user_Environment`), and the combined `tags` column mirrors them with `resourceTags/`
  (for example `resourceTags/Environment`). Tag-based allocation queries should use those
  spellings. Underscore-prefixed simulator tags are omitted.
- **SKUs, rate IDs and product families are synthetic.** `product_sku`, `product_instanceSKU`,
  `pricing_rate_code` and `pricing_rate_id` are stable hashes of the fields AWS documents, not
  AWS's own identifiers, and `product_product_family` is a CURGen display label.
- **Availability zones are fixed.** Zonal products bill in `<region>a`; regional and global
  products leave `line_item_availability_zone` null. The instance fields are populated only for
  products that have an instance type.
- **Usage is modelled per resource, not per request.** Per-request line items are not modelled, so
  a consumer that groups by `line_item_line_item_description` sees one bucket for ordinary usage
  (the column is populated only on commitment rows).

- **Lambda spend is flat.** Every function bills a fixed 1,000 invocations an hour at 100 ms, and
  `invoke_functions` does not change the bill. Do not use the `serverless` preset to test tooling
  that depends on Lambda usage changing.

## Pricing

- **Prices are a dated snapshot, not a live price list.** They come from the AWS Price List and go
  out of date as AWS changes prices. The [pricing reference](reference/pricing.md) shows the
  effective date, every price, and region coverage. A new snapshot replaces the old one through
  `make import-pricing`, which validates it first.
- **A few prices have no published source.** Examples are S3 Deep Archive storage, ECS Fargate
  Spot, SNS FIFO in GovCloud and some SQL Server EE classes. They are listed in the snapshot's
  `provenance.omitted`, fall back to documented defaults, and are recorded in the run manifest.
  With `--strict`, a fallback gives a non-zero exit.
- **Commitment rates come from a separate dated pricing artifact (`pricing/aws_commitments.parquet`),
  with optional per-scenario `discount_rate` / `effective_rate` overrides.** The bundled Parquet
  table carries public AWS list rates for EC2, RDS, ElastiCache, OpenSearch and Redshift RIs plus
  EC2, ECS Fargate and Lambda Savings Plans, loaded lazily only when a scenario declares
  commitments and refreshed through `make import-commitments-pricing`.

## Correctness and reproducibility

- **A run that silently degraded still exits `0`** unless you pass `--strict`. A scripted event
  whose selector matched nothing, or a price that fell back to a default, is reported on stderr
  and recorded under `diagnostics` in `manifest.json`, but doesn't fail the run. Use `--strict` in
  CI.
- **`manifest.json` has no expected costs, by design.** `expected_cost_changes[]` lists each
  scripted event's `hour` and `action`, plus a pointer to where the delta lives. The per-event
  delta can't be computed exactly at that point: `launch_instances` returns while instances are
  still pending, so its cost lands later. The authoritative deltas are in `ground_truth/*.jsonl`.
- **Byte-identical output holds within an environment, not across pyarrow versions.** pyarrow
  writes its own version into the Parquet footer, so the same simulation under two pyarrow versions
  gives identical rows but slightly different bytes.

## Output

- **Aggregated output mixes daily and hourly rows in one file.** AWS exports use one granularity.
  See [Daily aggregation](OUTPUT_FORMAT_SPEC.md#daily-aggregation).
- **FOCUS is experimental.** It is a preview, not the supported format (CUR 2.0 is). It
  populates 55 of 65 pinned columns, and is opt-in and always hourly. Output is partitioned by
  calendar month like CUR 2.0 (`focus/data/BILLING_PERIOD=...` plus a per-month manifest), and the
  renderer streams, so scale is no longer the limiting factor — the feature-gated
  capacity-allocation and contract columns are. See
  [FOCUS limits](guides/output-options.md#focus-limits).
- **There is no CSV output.** CUR 2.0 is Parquet only. CloudTrail and inventory outputs were
  removed to keep CURGen focused on billing data. The tag `pre-cloudtrail-inventory-removal` marks
  the last commit that had them.
