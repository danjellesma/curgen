# Pricing data

`aws_pricing.json` is CURGen's bundled AWS price snapshot. It is produced outside this
repository from the public AWS Price List offer files, never scraped at run time, and
never edited by hand. `aws_pricing.schema.json` is the contract:
[`docs/reference/pricing-schema.md`](../docs/reference/pricing-schema.md) renders it,
and [`docs/reference/pricing.md`](../docs/reference/pricing.md) renders this file's
contents, including every price and the full provenance.

## What the snapshot is

- **Version and dates:** see [`docs/reference/pricing.md`](../docs/reference/pricing.md) for the
  current schema version, the snapshot and price-effective dates, the exported services, and each
  offer's publication date.
- **Source:** `AWS Price List API (public on-demand offer files)`, in USD.
- **Price type:** on-demand list prices only. No Savings Plans, Reserved, Spot (except
  where a service key explicitly models it), negotiated rates, credits or free-tier
  subtraction. The first paid tier is exported. EC2 carries the Linux/Shared on-demand rate
  in `hourly_price` and nothing else per region: another operating system or tenancy is that
  rate plus a per-instance-type premium in the top-level `platform_premiums`, so the delta is
  listed once per type instead of once per region. A type with no premium for a platform falls
  back to the Linux/Shared rate and is recorded as a pricing fallback.
- **Coverage:** every exported service covers the same 36 standard AWS regions, GovCloud
  included. `preserved_services` is empty, so nothing is carried over from an earlier
  snapshot.
- **Inter-region transfer is stored per source region.** `data_transfer.inter_region_per_gb` holds the
  rate a source region charges most destinations and lists only the destinations that differ, which
  reproduces every pair AWS publishes for the 36 regions. See
  [Inter-region rates](#inter-region-rates) for where it comes from.
- **Monthly volume tiers are stored above the first.** API Gateway
  `requests_per_million_above` / `messages_per_million_above`, S3
  `data_transfer.out_per_gb_above` and CloudFront `data_transfer_over_5120tb_per_gb` carry the
  published tiers after the first. See [Volume tiers](#volume-tiers) for where they come from.
- **Bedrock is a curated representative model set.** The Bedrock block carries a fixed
  representative set of models per vendor (CloudCostDB request CG-29), not every model on the
  offer, so a scenario that names another model falls back with a pricing diagnostic instead
  of billing it. The chosen models and their rates are in
  [`docs/reference/pricing.md`](../docs/reference/pricing.md).
- **SageMaker is a curated set of instance types.** AWS sells about 400, so the exporter carries a
  representative set. A type has one `hourly_price` when AWS sells it for hosting, notebooks,
  training, processing and transform at the same rate. Otherwise it has a price for each use AWS
  sells, and a missing use means AWS doesn't sell it in that region.
- **Per-offer dates:** every AWS offer used is dated from its own offer file
  (`provenance.offers`), rather than from a single snapshot date.
- **Region-independent values live once.** The top-level `global` block holds the values that
  are identical in every region — the EKS extended-support surcharge and the vCPU count of
  every RDS DB instance class. A region block holds only the values that actually vary.

## Deliberately omitted values

Where the offer has no usable row, the key is omitted and listed in `provenance.omitted`;
CURGen falls back to a documented default and records the fallback as a diagnostic. Look
for `pricing_fallbacks` in a run manifest (and `--strict` to make a fallback fail a run).
The current omissions are:

- **S3 `DEEP_ARCHIVE` storage.** The AmazonS3 offer has a staging fee but no
  `TimedStorage-GDA-ByteHrs` row, so no storage price is published.
- **ECS Fargate Spot.** The AmazonECS offer carries no Fargate Spot rows, and Spot prices
  float, so they are not scraped from the web page.
- **Data transfer from `ap-southeast-3` to `ap-northeast-3` and `sa-east-1`.** The AWSDataTransfer
  offer has the free inbound rows for these pairs but no outbound rate.
- **SNS FIFO in `us-gov-east-1` / `us-gov-west-1`.** The offer has no FIFO publish rows in
  GovCloud. FIFO is priced in every other region.
- **Athena capacity reservations and Glue Flex jobs in some regions.** AWS doesn't sell them in
  every region; `provenance.omitted` lists the ones without.
- **SQL Server EE instance classes sold only unbundled.** Only licence-excluded rows exist for
  classes such as `m7i`, `m8a`, `m8i`, `m8id`, `r7i`, `r8a`, `r8i`, `r8id` and `x2m` (the full
  list is in [`docs/reference/pricing.md`](../docs/reference/pricing.md)). Publishing those
  would understate cost, so they are omitted; CURGen's fallback is floored at the EC2
  infrastructure cost for the class.

## Constants and derived values

- **Constants** are AWS product specifications rather than prices: the gp3 baseline of
  3,000 IOPS and 125 MiB/s, and the RDS vCPU count per DB instance class
  (`global.rds.instance_vcpus`). They are listed in `provenance.constants`.
- **Derived** values are computed from other exported values by a documented formula:
  DynamoDB `storage.gb_per_hour` (the GB-month price ÷ 730, 6 dp), Lambda
  `base_hourly_rates.*` (`memory_mb / 1024 × duration_price_per_gb_second × 3600`,
  4 dp), and the EC2 `platform_premiums` (each instance type's most common regional
  platform-minus-Linux difference, so one value prices the type in every region). They are
  listed in `provenance.derived`, and `curation_notes` states the premium rule and how many
  region entries differ from it.

CloudFront is priced by edge geography rather than region. Every region block carries
the rates of the geography that region belongs to; the region-to-geography table, and the
two edge cases (`mx-central-1` uses the United States rates, `ap-southeast-6` uses
Australia), are recorded in `provenance.curation_notes`.
CURGen's CloudFront line items carry the same geography as a `line_item_usage_type` prefix
(`US-DataTransfer-Out-Bytes`, `EU-Requests-Tier2-HTTPS`), so a row's prefix and its rate agree.

## Reserved Instance and Savings Plan rates

`commitments/` holds one CSV per service and commitment family, with one line per offering and one
column per region. An empty cell means AWS does not sell it there. A Savings Plan cell is the
published rate. A Reserved Instance cell is `upfront fee+hourly fee`: `438+0.05` is $438 upfront and
$0.05 an hour. Its effective rate is not stored, because it is the hourly fee plus the upfront fee
spread over the term (8,760 hours for one year, 26,280 for three).

The files are text so that a refresh adds only its changed lines to git, and a pull request shows
them. They arrive as one Parquet table, which `make import-commitments-pricing` checks, converts and
reads back to confirm that every rate survived. The table is not committed;
`aws_commitments_provenance.json` keeps its SHA-256.

## Refreshing the snapshot

A new delivery is validated and imported, never copied over the file by hand:

```bash
# Validate without copying, and print the scenario fallback diff:
uv run python scripts/import_pricing.py "$CURGEN_PRICING_HANDOFF" --check-only

# Validate and copy only aws_pricing.json into pricing/:
make import-pricing SRC="$CURGEN_PRICING_HANDOFF"

# Regenerate the reference docs, then regenerate any golden fixtures the prices move.
uv run python scripts/gen_docs.py
make all
```

The import gate checks the schema, completeness against `provenance.omitted`, provenance
shape, forbidden content, every removed or sharply changed price against the current artifact,
and scenario fallbacks (current → candidate). A price that disappears, or moves by more than
10%, stops the import until you accept it with `--allow-removed` or `--allow-price-change`. An exported service that still falls back on a key it does not list
as omitted fails the import.

### Inter-region rates

The exporter does not carry `data_transfer.inter_region_per_gb` yet, so
`scripts/build_inter_region_rates.py` builds it from the AWSDataTransfer offer. It takes the offer
version the artifact is already dated to and writes a handoff that the normal import checks:

```bash
uv run python scripts/build_inter_region_rates.py OFFER_JSON HANDOFF_DIR
make import-pricing SRC=HANDOFF_DIR
```

A new exporter delivery without this block is refused, because its prices would disappear. Run the
script on it first, with `--artifact` and the matching offer version.

### Volume tiers

The exporter does not carry the monthly volume tiers after the first yet, so
`scripts/build_volume_tiers.py` builds them from the AmazonApiGateway, AWSDataTransfer and
AmazonCloudFront offers. It checks the existing first tiers and every existing CloudFront data
transfer tier against those offers, and writes a handoff that the normal import checks:

```bash
uv run python scripts/build_volume_tiers.py API_GATEWAY_OFFER_JSON DATA_TRANSFER_OFFER_JSON \
  CLOUDFRONT_OFFER_JSON HANDOFF_DIR
make import-pricing SRC=HANDOFF_DIR
```

Each offer must be the version the artifact's `provenance.offers` is dated to. A new exporter
delivery without these keys is refused, because their prices would disappear. Run the script on it
first, with `--artifact` and the matching offer versions.

### DynamoDB Standard-IA

The exporter carries only DynamoDB's Standard table class, so
`scripts/build_dynamodb_standard_ia.py` adds `dynamodb.<region>.standard_ia` from the
AmazonDynamoDB offer, of the version the artifact is dated to:

```bash
uv run python scripts/build_dynamodb_standard_ia.py OFFER_JSON HANDOFF_DIR
make import-pricing SRC=HANDOFF_DIR
```

It stops if a region has no single, untiered rate for any of the five `IA-` usage types. Storage is
stored as the published GB-month price. A new exporter delivery without this block is refused,
because its prices would disappear. Run the script on it first, with `--artifact`.

### DynamoDB reserved capacity

The exporter does not carry DynamoDB reserved capacity prices yet, so
`scripts/build_dynamodb_reserved_capacity.py` builds them from the regional AmazonDynamoDB offers.
It writes a handoff with every other commitment rate carried over, which the normal import checks:

```bash
uv run python scripts/build_dynamodb_reserved_capacity.py OFFER_DIR HANDOFF_DIR
make import-commitments-pricing SRC=HANDOFF_DIR
```

`OFFER_DIR` holds one `<region>.json` per region the artifact prices DynamoDB in, all of the version
`aws_pricing.json` is dated to. Rates are per capacity unit. AWS names the payment option
`Heavy Utilization` in every region except `ap-southeast-6`, where it is `Partial Upfront`, and the
file keeps the published name. A new exporter delivery without these rates is refused, because they
would disappear. Import it with `--allow-removed`, then run the script again.

## Where each file came from

[`pricing.lock.json`](pricing.lock.json) is written by the import scripts and nothing else. For
`aws_pricing.json` and the commitment rates it records:

- the SHA-256 of each file;
- the exporter commit and the CloudCostDB data snapshot it was built from;
- the publication date of every AWS offer used;
- every removed price or large price move the maintainer accepted.

Check the files against it with `uv run python scripts/pricing_audit.py`; CI does the same. An
edit by hand fails that check, so a new price always goes schema first, then exporter, then
import. An entry with a `note` and no commit was imported before the lock file existed; its next
import fills them in.
