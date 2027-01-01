<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Pricing Reference

Generated from `pricing/aws_pricing.json` (schema version `2.10.0`, `last_updated` **2026-12-31**).

This is a **snapshot**, not a live price list. It is produced outside this repository from the public AWS Price List offer files, in the layout `pricing/aws_pricing.schema.json` defines, and only replaces the bundled file through `make import-pricing`, which validates it first. Refresh it out of band; no run or test fetches prices.

## Provenance

| Field | Value |
|---|---|
| Source | `AWS Price List API (public on-demand offer files)` |
| Currency | `USD` |
| Price type | On-demand list prices. No Savings Plans, Reserved, Spot (except where a service key says spot), negotiated rates, credits or free tier. |
| Price effective date | `2026-12-01` |
| Region policy | 36 standard AWS regions including GovCloud; Local Zones, Wavelength Zones and Outposts excluded |
| Generator version | `0.11.0` |
| Exported services | 26 |
| Preserved services | none |

### Offer publication dates

Every AWS offer the artifact draws on is dated from its own offer file.

| AWS offer | Publication date |
|---|---|
| `AWSDataTransfer` | `2026-12-16` |
| `AWSELB` | `2026-12-10` |
| `AWSGlue` | `2026-12-29` |
| `AWSLambda` | `2026-12-10` |
| `AWSQueueService` | `2026-12-10` |
| `AWSSecretsManager` | `2026-12-10` |
| `AmazonApiGateway` | `2026-12-10` |
| `AmazonAthena` | `2026-12-01` |
| `AmazonBedrock` | `2026-12-29` |
| `AmazonBedrockFoundationModels` | `2026-12-22` |
| `AmazonBedrockService` | `2026-12-30` |
| `AmazonCloudFront` | `2026-12-18` |
| `AmazonCloudWatch` | `2026-12-17` |
| `AmazonDynamoDB` | `2026-12-10` |
| `AmazonEC2` | `2026-12-29` |
| `AmazonECS` | `2026-12-10` |
| `AmazonEKS` | `2026-12-15` |
| `AmazonES` | `2026-12-10` |
| `AmazonElastiCache` | `2026-12-24` |
| `AmazonRDS` | `2026-12-18` |
| `AmazonRedshift` | `2026-12-11` |
| `AmazonS3` | `2026-12-14` |
| `AmazonSNS` | `2026-12-15` |
| `AmazonSageMaker` | `2026-12-29` |
| `AmazonVPC` | `2026-12-14` |
| `awskms` | `2026-12-10` |

### Deliberately omitted keys

These schema keys have no AWS source in the offer files. CURGen falls back on them and records the fallback as a diagnostic; they are never filled with a fabricated price.

<details>
<summary>102 omitted key glob(s)</summary>

```
athena.ap-southeast-6.capacity_per_dpu_hour
athena.il-central-1.capacity_per_dpu_hour
athena.me-central-1.capacity_per_dpu_hour
athena.me-south-1.capacity_per_dpu_hour
athena.us-gov-east-1.capacity_per_dpu_hour
athena.us-gov-west-1.capacity_per_dpu_hour
data_transfer.inter_region_per_gb.ap-southeast-3.ap-northeast-3
data_transfer.inter_region_per_gb.ap-southeast-3.sa-east-1
ecs.*.fargate_spot.*
glue.ap-east-2.etl_flex_per_dpu_hour
glue.ap-south-2.etl_flex_per_dpu_hour
glue.ap-southeast-3.etl_flex_per_dpu_hour
glue.ap-southeast-4.etl_flex_per_dpu_hour
glue.ap-southeast-5.etl_flex_per_dpu_hour
glue.ap-southeast-6.etl_flex_per_dpu_hour
glue.ap-southeast-7.etl_flex_per_dpu_hour
glue.ca-west-1.etl_flex_per_dpu_hour
glue.eu-central-2.etl_flex_per_dpu_hour
glue.eu-south-2.etl_flex_per_dpu_hour
glue.il-central-1.etl_flex_per_dpu_hour
glue.me-central-1.etl_flex_per_dpu_hour
glue.mx-central-1.etl_flex_per_dpu_hour
glue.us-gov-east-1.etl_flex_per_dpu_hour
glue.us-gov-west-1.etl_flex_per_dpu_hour
rds.*.sqlserver-ee.db.m7i.12xlarge.*
rds.*.sqlserver-ee.db.m7i.16xlarge.*
rds.*.sqlserver-ee.db.m7i.24xlarge.*
rds.*.sqlserver-ee.db.m7i.2xlarge.*
rds.*.sqlserver-ee.db.m7i.48xlarge.*
rds.*.sqlserver-ee.db.m7i.4xlarge.*
rds.*.sqlserver-ee.db.m7i.8xlarge.*
rds.*.sqlserver-ee.db.m7i.xlarge.*
rds.*.sqlserver-ee.db.m8a.12xlarge.*
rds.*.sqlserver-ee.db.m8a.16xlarge.*
rds.*.sqlserver-ee.db.m8a.2xlarge.*
rds.*.sqlserver-ee.db.m8a.4xlarge.*
rds.*.sqlserver-ee.db.m8a.8xlarge.*
rds.*.sqlserver-ee.db.m8a.xlarge.*
rds.*.sqlserver-ee.db.m8i.12xlarge.*
rds.*.sqlserver-ee.db.m8i.16xlarge.*
rds.*.sqlserver-ee.db.m8i.24xlarge.*
rds.*.sqlserver-ee.db.m8i.2xlarge.*
rds.*.sqlserver-ee.db.m8i.32xlarge.*
rds.*.sqlserver-ee.db.m8i.48xlarge.*
rds.*.sqlserver-ee.db.m8i.4xlarge.*
rds.*.sqlserver-ee.db.m8i.8xlarge.*
rds.*.sqlserver-ee.db.m8i.96xlarge.*
rds.*.sqlserver-ee.db.m8i.xlarge.*
rds.*.sqlserver-ee.db.m8id.12xlarge.*
rds.*.sqlserver-ee.db.m8id.16xlarge.*
rds.*.sqlserver-ee.db.m8id.24xlarge.*
rds.*.sqlserver-ee.db.m8id.2xlarge.*
rds.*.sqlserver-ee.db.m8id.32xlarge.*
rds.*.sqlserver-ee.db.m8id.48xlarge.*
rds.*.sqlserver-ee.db.m8id.4xlarge.*
rds.*.sqlserver-ee.db.m8id.8xlarge.*
rds.*.sqlserver-ee.db.m8id.96xlarge.*
rds.*.sqlserver-ee.db.m8id.xlarge.*
rds.*.sqlserver-ee.db.r7i.12xlarge.*
rds.*.sqlserver-ee.db.r7i.16xlarge.*
rds.*.sqlserver-ee.db.r7i.24xlarge.*
rds.*.sqlserver-ee.db.r7i.2xlarge.*
rds.*.sqlserver-ee.db.r7i.48xlarge.*
rds.*.sqlserver-ee.db.r7i.4xlarge.*
rds.*.sqlserver-ee.db.r7i.8xlarge.*
rds.*.sqlserver-ee.db.r7i.xlarge.*
rds.*.sqlserver-ee.db.r8a.12xlarge.*
rds.*.sqlserver-ee.db.r8a.16xlarge.*
rds.*.sqlserver-ee.db.r8a.2xlarge.*
rds.*.sqlserver-ee.db.r8a.4xlarge.*
rds.*.sqlserver-ee.db.r8a.8xlarge.*
rds.*.sqlserver-ee.db.r8a.xlarge.*
rds.*.sqlserver-ee.db.r8i.12xlarge.*
rds.*.sqlserver-ee.db.r8i.16xlarge.*
rds.*.sqlserver-ee.db.r8i.24xlarge.*
rds.*.sqlserver-ee.db.r8i.2xlarge.*
rds.*.sqlserver-ee.db.r8i.32xlarge.*
rds.*.sqlserver-ee.db.r8i.48xlarge.*
rds.*.sqlserver-ee.db.r8i.4xlarge.*
rds.*.sqlserver-ee.db.r8i.8xlarge.*
rds.*.sqlserver-ee.db.r8i.96xlarge.*
rds.*.sqlserver-ee.db.r8i.xlarge.*
rds.*.sqlserver-ee.db.r8id.12xlarge.*
rds.*.sqlserver-ee.db.r8id.16xlarge.*
rds.*.sqlserver-ee.db.r8id.24xlarge.*
rds.*.sqlserver-ee.db.r8id.2xlarge.*
rds.*.sqlserver-ee.db.r8id.32xlarge.*
rds.*.sqlserver-ee.db.r8id.48xlarge.*
rds.*.sqlserver-ee.db.r8id.4xlarge.*
rds.*.sqlserver-ee.db.r8id.8xlarge.*
rds.*.sqlserver-ee.db.r8id.96xlarge.*
rds.*.sqlserver-ee.db.r8id.xlarge.*
rds.*.sqlserver-ee.db.x2m.16xlarge.*
rds.*.sqlserver-ee.db.x2m.24xlarge.*
rds.*.sqlserver-ee.db.x2m.2xlarge.*
rds.*.sqlserver-ee.db.x2m.32xlarge.*
rds.*.sqlserver-ee.db.x2m.4xlarge.*
rds.*.sqlserver-ee.db.x2m.8xlarge.*
rds.*.sqlserver-ee.db.x2m.xlarge.*
s3.*.storage.DEEP_ARCHIVE.per_gb_month
sns.us-gov-east-1.publish.fifo_per_million
sns.us-gov-west-1.publish.fifo_per_million
```

</details>

### Constants and derived values

**Constants** (AWS product specifications, not prices): `ebs.*.gp3.baseline_iops`, `ebs.*.gp3.baseline_throughput_mbps`, `global.rds.instance_vcpus`.

**Derived** (computed from other exported values by a documented formula): `data_transfer.inter_region_per_gb.*.default`, `dynamodb.*.storage.gb_per_hour`, `lambda.*.base_hourly_rates.*`, `platform_premiums.ec2.*.*.*`.

<details>
<summary>Curation notes</summary>

Regions: 36 standard AWS regions including us-gov-east-1 and us-gov-west-1; Local Zones, Wavelength Zones and Outposts excluded; EC2: operatingSystem Linux, tenancy Shared, preInstalledSw NA, capacitystatus Used, licenseModel No License required, termType OnDemand; every instance type sold in the region carries its hourly_price only; EC2 Windows: the Windows/Shared on-demand rate minus the Linux/Shared rate depends on the instance type and not the region, so platform_premiums.ec2.Windows.Shared holds each type's most common difference across the regions that sell both, rounded to 6 dp with ties broken by the lower value, in USD per hour added to that type's Linux/Shared hourly_price. A type in the table has a Windows rate (license included, no pre-installed software) everywhere its Linux rate is sold and an absent type has none. 233 of 15086 Windows region entries differ from their type's value, in the families c1, c3, c4, c7i-flex, cr1, d2, g2, i2, m1, m2, m3, m7i-flex, r3, t1, t2. Types whose most common difference is zero carry no entry, because every price here is positive: t1.micro. RHEL, SUSE and Dedicated tenancy are not exported; EBS: first IOPS tier for io1/io2; gp3 throughput converted from GiBps-month to MiBps-month by dividing by 1024 (6 dp); gp3 baseline 3000 IOPS and 125 MiB/s are product constants; EBS snapshots: snapshot.standard is EBS:SnapshotUsage and snapshot.archive is EBS:SnapshotArchiveStorage, EBS:SnapshotArchiveRetrieval and EBS:SnapshotArchiveEarlyDelete, which AWS charges per GB-month of the 90-day archive minimum not served. Each has one untiered rate per region. Snapshots on Outposts, snapshot copy, Fast Snapshot Restore and the direct APIs are not exported; ELB: AWSELB offer; Application, Network and Gateway Load Balancer hourly and LCU rates; classic Load Balancer, IdleLCU-Hr, ReservedLCU-Hr and Trust Store rows excluded; NAT Gateway: operation NatGateway only; Regional NAT Gateway rows excluded; S3: first tier of each ByteHrs storage class; INTELLIGENT_TIERING uses the Frequent Access tier; request rates from Requests-Tier1 (PUT) and Requests-Tier2 (GET) multiplied by 1000; data_transfer.out_per_gb from AWSDataTransfer DataTransfer-Out-Bytes first tier (0-10 TB), and out_per_gb_above holds every later tier of that meter keyed by its starting monthly GB. DEEP_ARCHIVE is omitted: the AmazonS3 offer has no TimedStorage-GDA-ByteHrs row, only TimedStorage-GDA-Staging. per_gb_month_above holds the later monthly bands of TimedStorage-ByteHrs and TimedStorage-INT-FA-ByteHrs, keyed by starting GB. retrieval is Retrieval-SIA, Retrieval-ZIA, Retrieval-GIR and Standard-Retrieval-Bytes (operation RestoreObject); Glacier bulk retrieval is free in every region and expedited retrieval is not exported. early_delete is the EarlyDelete rate of each class. Lifecycle transitions (Requests-Tier3 and Requests-Tier4, by operation) and Monitoring-Automation-INT are multiplied by 1000; Athena: DataScannedInTB and ReservedCapacityInDPUHours; Spark and DuckDB engine rows excluded. Capacity reservations are not sold in every region; Glue: ETL-DPU-Hour, ETL-Flex-DPU-Hour and Crawler-DPU-Hour; the -Gen2 rates of Glue 6.0, memory-optimized, Ray, interactive session and DataBrew rows excluded. Catalog-Storage multiplied by 100000 and Catalog-Request by 1e6. Flex jobs are not sold in every region; SageMaker: Host, Notebk, Train, Processing and Tsform instance-hours for a representative set of 42 ml instance types. hourly_price means the type is sold for all five uses at that rate; otherwise each use sold has its own key. Studio, HyperPod, asynchronous and serverless inference, storage and Savings Plans excluded. A type or use absent from a region is availability, not a gap; RDS: deploymentOption Single-AZ exact; operation CreateDBInstance, RDS Custom operations excluded; mysql/postgres/mariadb licenseModel 'No license required'; oracle-ee licenseModel 'Bring your own license' with databaseEdition Enterprise; sqlserver-ee licenseModel 'License included' with databaseEdition Enterprise; storage, IOPS and backup rates are region-level. SQL Server classes whose price excludes the license fee are omitted: sqlserver-ee 75 classes / 1293 region-class pairs; DynamoDB: provisioned, on_demand and storage are the Standard table class, with storage gb_per_hour = GB-month price / 730 (6 dp); standard_ia is the Standard-IA table class from the IA- usage types, with storage as the published GB-month price; on-demand request rates of both are multiplied by 1e6; ElastiCache: Redis rows only for redis (Valkey rows excluded); Memcached rows for memcached; Lambda: x86 duration first tier (Lambda-GB-Second) and Request; base_hourly_rates are derived as memory_mb / 1024 x duration_price_per_gb_second x 3600, rounded to 4 dp; RDS Extended Support: ExtendedSupport:Yr1-Yr2 and ExtendedSupport:Yr3 per vCPU-hour for MySQL and PostgreSQL, per region; every engine version carries the same rate. Aurora's Extended Support is not exported. global.rds.instance_vcpus is the offer's vCPU attribute for each exported class, identical in every region; Aurora: rds aurora holds Aurora MySQL (operation CreateDBInstance:0016) and Aurora PostgreSQL (CreateDBInstance:0021). instances lists each class with the configurations sold in the region: hourly_price from InstanceUsage and io_optimized_hourly_price from InstanceUsageIOOptimized are the Aurora PostgreSQL rates, or the Aurora MySQL rates where only it sells the class and configuration, and a mysql_ key is present only where both sell it and the Aurora MySQL rate differs. A class or configuration absent from a region is not sold there and is not in omitted. Serverless v2, storage, I/O and backup rates are the same for both engines; I/O requests are multiplied by 1e6. Serverless v1, Limitless, Backtrack, Global Database and RDS Proxy rows are not exported; Inter-AZ data transfer: data_transfer.regional_per_gb is AWSDataTransfer DataTransfer-Regional-Bytes, charged in each direction and identical in every region; Inter-region data transfer: AWSDataTransfer AWS-Out-Bytes rows with transferType InterRegion Outbound whose two ends are both of location type AWS Region, one price per pair with no volume tiers. data_transfer.inter_region_per_gb holds, per source region, the most common rate over its destinations (ties broken by the lower value) as default and every destination that differs in exceptions, so each published rate is reproduced exactly. Destinations with no outbound row are listed in unpriced and in omitted. InterRegion Inbound rows are zero and are not exported; EKS: standard-support control plane (AmazonEKS-Hours:perCluster) and the extended-support surcharge (AmazonEKS-Hours:extendedSupport), which is identical in every region and stored once in the top-level global block; provisioned tiers, Auto Mode management fees and Hybrid Nodes are not exported; nodegroup is not exported because node groups are priced from ec2; ECS: Fargate Linux x86_64 vCPU and memory rates. The AmazonECS offer has no Fargate Spot rows, so fargate_spot is omitted rather than scraped; OpenSearch: on-demand *.search node types (ESInstance) and gp3/gp2 storage; API Gateway: ApiGatewayRequest, ApiGatewayHttpRequest and ApiGatewayMessage first tiers, with every later tier in requests_per_million_above and messages_per_million_above, keyed by its starting monthly volume; WebSocket connection minutes have one tier. All are multiplied by 1e6; CloudFront: requests_per_10000 = Requests-Tier2-HTTPS x 10000; data transfer out from the seven DataTransfer-Out-Bytes monthly tiers. CloudFront is priced by edge geography, and this is the proposed region-to-geography table (pending approval on first delivery): United States = us-east-1, us-east-2, us-west-1, us-west-2, us-gov-east-1, us-gov-west-1, mx-central-1; Canada = ca-central-1, ca-west-1; Europe = eu-central-1, eu-central-2, eu-north-1, eu-south-1, eu-south-2, eu-west-1, eu-west-2, eu-west-3; Middle East = il-central-1, me-central-1, me-south-1; South Africa = af-south-1; South America = sa-east-1; Japan = ap-northeast-1, ap-northeast-3; India = ap-south-1, ap-south-2; Australia = ap-southeast-2, ap-southeast-4, ap-southeast-6; Asia Pacific = ap-east-1, ap-east-2, ap-northeast-2, ap-southeast-1, ap-southeast-3, ap-southeast-5, ap-southeast-7. The offer has no Mexico bucket, so mx-central-1 uses United States; New Zealand (ap-southeast-6) uses Australia; Israel (il-central-1) uses Middle East.; Redshift: provisioned on-demand Node:<type> hourly rates (dc2, ra3, rg); Serverless, Concurrency Scaling, Managed Storage, Storage Snapshot and Reserved terms excluded; SQS: standard and FIFO first paid tier, multiplied by 1e6; fair-queue meters excluded; SNS: publish Requests-Tier1 first paid tier (after the 1,000,000-request monthly free band) and FIFO F-Request-Tier1, both multiplied by 1e6. FIFO payload-GB (F-Ingress-Tier1) and delivery attempts are separate charges and are not exported; CloudWatch: cloudwatch holds custom metrics, alarms and API requests from the CW: usage types. custom_metrics is CW:MetricMonitorUsage, with every later tier in per_metric_month_above keyed by its starting monthly metric count; alarms are CW:AlarmMonitorUsage, CW:HighResAlarmMonitorUsage and CW:CompositeAlarmMonitorUsage; api_requests are CW:Requests and CW:GMD-Metrics (operation GetMetricData), multiplied by 1000. Dashboards have one price for every region, so DashboardsUsageHour, which equals DashboardsUsageHour-Basic, is stored once in global.cloudwatch. The Global- free-tier rows, other alarm types, Container Insights, Synthetics, RUM and metric streams are not exported; CloudWatch Logs: DataProcessing-Bytes Standard log class first tier for ingestion; TimedStorage-ByteHrs for archived log storage; the offer's other CloudWatch features are not part of this service; KMS: KMS-Keys for key_per_month; KMS-Requests for symmetric requests; KMS-Requests-Asymmetric for asymmetric requests (excluding RSA 2048 and GenerateDataKeyPair), multiplied by 10000. The RSA 2048 and GenerateDataKeyPair meters are separate and are not exported; Secrets Manager: AWSSecretsManager-Secrets for secret_per_month; the API request rate multiplied by 10000; VPC: AmazonVPC rows of location type AWS Region. public_ipv4 is PublicIPv4:InUseAddress and PublicIPv4:IdleAddress per address-hour; interface_endpoint is operation VpcEndpoint, with VpcEndpoint-Hours per endpoint-hour in each Availability Zone and VpcEndpoint-Bytes per GB, every later tier keyed by its starting monthly GB; transit_gateway is operation TransitGatewayVPC only, TransitGateway-Hours per attachment-hour and TransitGateway-Bytes per GB. Gateway Load Balancer, resource, service and tunnel endpoints, contiguous IPv4 blocks and the other attachment types are not exported; Bedrock: AmazonBedrock, AmazonBedrockFoundationModels and AmazonBedrockService offers, on-demand token rates in USD per million tokens (1K-token rates multiplied by 1000, 6 dp); tier and metric come from usageType; flex, priority, latency-optimized, long-context, 1-hour and 30-minute cache write, speech, audio, image, video, customization, embedding, rerank and prompt-optimization rates are excluded, and provisioned throughput, custom model import, agents, flows, guardrails, knowledge bases, data automation and model evaluation are out of scope. A region block lists only the models the offers sell there, so a model absent from a region is availability, not a gap, and nothing for this service is in omitted. This is a curated representative set (request CG-29), not every model: it carries 22 models across 36 regions and leaves out 115 further model names the offers price, not counting those of TwelveLabs. A listed model that the offers stop selling fails the export rather than shrinking the set, as does a region where no listed model is sold. Model aliases: the (Amazon Bedrock Edition) suffix is removed; Cohere Command R to Command R; Cohere Command R+ to Command R+; Cohere Generate Model - Command to Command; Cohere Generate Model - Command-Light to Command Light; Meta Llama 2 Chat 13B to Llama 2 Chat 13B; Meta Llama 2 Chat 70B to Llama 2 Chat 70B; OpenAI GPT-6 Astra to GPT-6 Astra; usage types TitanTextG1-Express and TitanTextG1-Lite are exported as Titan Text G1 Express and Titan Text G1 Lite. Qwen3 Next 80B A3B and qwen3-next-80b-a3b stay separate keys because both are sold in ap-south-1 at different prices. Dropped SKUs: Claude, Claude (100K) and Claude Instant (100K) in AmazonBedrockFoundationModels, and custom-model token rows in AmazonBedrock. Inferred providers: Provider is blank on the AmazonBedrock rows for Nova and Titan (Amazon), Llama 3.1 to 3.3 (Meta), GPT-5.4 and GPT-5.6 (OpenAI) and Grok 4.3 and 4.6 (xAI), so it is inferred from the model and usageType; AmazonBedrockFoundationModels gives Provider Amazon for Llama 2 Chat 13B and 70B, which are exported under Meta. Duplicates: 1622 model, tier and metric keys appear on more than one offer row with agreeing prices, and each keeps the lexicographically smallest usageType. Half-priced tiers: 62 tiers with only an input or only an output rate are left out, as are 5 model and region pairs with no complete standard or global_standard tier. Zero rates: 61 in-scope offer rows priced at zero are not exported. Cache writes: the cache write key is the 5-minute rate; Amazon Ergo 1.0, Daybreak Blue: GPT-5.6 Sol, Daybreak Blue: GPT-6 Luna, Daybreak Blue: GPT-6 Sol, Daybreak Red: GPT-5.6 Cyber, Daybreak Red: GPT-6 Cyber, Daybreak Red: GPT-6.2 Cyber, GLM 5.4, GPT-5.6 Luna, GPT-5.6 Sol, GPT-5.6 Terra, GPT-6 Astra, GPT-6 Luna, GPT-6 Sol, GPT-6.1 Sol, GPT-6.1 Terra, GPT-6.2 Astra, GPT-6.2 Sol, GPT-6.3 Astra, Kimi K3, [AWS GovCloud (US)] OpenAI GPT-5.6 Cyber, [AWS GovCloud (US)] OpenAI GPT-5.6 Luna, [AWS GovCloud (US)] OpenAI GPT-5.6 Terra publish only a 30-minute cache write, so they carry cache read without cache write; Free tiers are never subtracted: the first paid tier is exported, and the later tiers only where a key names them. omitted, constants and derived name the exceptions. Omitted: athena.ap-southeast-6.capacity_per_dpu_hour, athena.il-central-1.capacity_per_dpu_hour, athena.me-central-1.capacity_per_dpu_hour, athena.me-south-1.capacity_per_dpu_hour, athena.us-gov-east-1.capacity_per_dpu_hour, athena.us-gov-west-1.capacity_per_dpu_hour, data_transfer.inter_region_per_gb.ap-southeast-3.ap-northeast-3, data_transfer.inter_region_per_gb.ap-southeast-3.sa-east-1, ecs.*.fargate_spot.*, glue.ap-east-2.etl_flex_per_dpu_hour, glue.ap-south-2.etl_flex_per_dpu_hour, glue.ap-southeast-3.etl_flex_per_dpu_hour, glue.ap-southeast-4.etl_flex_per_dpu_hour, glue.ap-southeast-5.etl_flex_per_dpu_hour, glue.ap-southeast-6.etl_flex_per_dpu_hour, glue.ap-southeast-7.etl_flex_per_dpu_hour, glue.ca-west-1.etl_flex_per_dpu_hour, glue.eu-central-2.etl_flex_per_dpu_hour, glue.eu-south-2.etl_flex_per_dpu_hour, glue.il-central-1.etl_flex_per_dpu_hour, glue.me-central-1.etl_flex_per_dpu_hour, glue.mx-central-1.etl_flex_per_dpu_hour, glue.us-gov-east-1.etl_flex_per_dpu_hour, glue.us-gov-west-1.etl_flex_per_dpu_hour, rds.*.sqlserver-ee.db.m7i.12xlarge.*, rds.*.sqlserver-ee.db.m7i.16xlarge.*, rds.*.sqlserver-ee.db.m7i.24xlarge.*, rds.*.sqlserver-ee.db.m7i.2xlarge.*, rds.*.sqlserver-ee.db.m7i.48xlarge.*, rds.*.sqlserver-ee.db.m7i.4xlarge.*, rds.*.sqlserver-ee.db.m7i.8xlarge.*, rds.*.sqlserver-ee.db.m7i.xlarge.*, rds.*.sqlserver-ee.db.m8a.12xlarge.*, rds.*.sqlserver-ee.db.m8a.16xlarge.*, rds.*.sqlserver-ee.db.m8a.2xlarge.*, rds.*.sqlserver-ee.db.m8a.4xlarge.*, rds.*.sqlserver-ee.db.m8a.8xlarge.*, rds.*.sqlserver-ee.db.m8a.xlarge.*, rds.*.sqlserver-ee.db.m8i.12xlarge.*, rds.*.sqlserver-ee.db.m8i.16xlarge.*, rds.*.sqlserver-ee.db.m8i.24xlarge.*, rds.*.sqlserver-ee.db.m8i.2xlarge.*, rds.*.sqlserver-ee.db.m8i.32xlarge.*, rds.*.sqlserver-ee.db.m8i.48xlarge.*, rds.*.sqlserver-ee.db.m8i.4xlarge.*, rds.*.sqlserver-ee.db.m8i.8xlarge.*, rds.*.sqlserver-ee.db.m8i.96xlarge.*, rds.*.sqlserver-ee.db.m8i.xlarge.*, rds.*.sqlserver-ee.db.m8id.12xlarge.*, rds.*.sqlserver-ee.db.m8id.16xlarge.*, rds.*.sqlserver-ee.db.m8id.24xlarge.*, rds.*.sqlserver-ee.db.m8id.2xlarge.*, rds.*.sqlserver-ee.db.m8id.32xlarge.*, rds.*.sqlserver-ee.db.m8id.48xlarge.*, rds.*.sqlserver-ee.db.m8id.4xlarge.*, rds.*.sqlserver-ee.db.m8id.8xlarge.*, rds.*.sqlserver-ee.db.m8id.96xlarge.*, rds.*.sqlserver-ee.db.m8id.xlarge.*, rds.*.sqlserver-ee.db.r7i.12xlarge.*, rds.*.sqlserver-ee.db.r7i.16xlarge.*, rds.*.sqlserver-ee.db.r7i.24xlarge.*, rds.*.sqlserver-ee.db.r7i.2xlarge.*, rds.*.sqlserver-ee.db.r7i.48xlarge.*, rds.*.sqlserver-ee.db.r7i.4xlarge.*, rds.*.sqlserver-ee.db.r7i.8xlarge.*, rds.*.sqlserver-ee.db.r7i.xlarge.*, rds.*.sqlserver-ee.db.r8a.12xlarge.*, rds.*.sqlserver-ee.db.r8a.16xlarge.*, rds.*.sqlserver-ee.db.r8a.2xlarge.*, rds.*.sqlserver-ee.db.r8a.4xlarge.*, rds.*.sqlserver-ee.db.r8a.8xlarge.*, rds.*.sqlserver-ee.db.r8a.xlarge.*, rds.*.sqlserver-ee.db.r8i.12xlarge.*, rds.*.sqlserver-ee.db.r8i.16xlarge.*, rds.*.sqlserver-ee.db.r8i.24xlarge.*, rds.*.sqlserver-ee.db.r8i.2xlarge.*, rds.*.sqlserver-ee.db.r8i.32xlarge.*, rds.*.sqlserver-ee.db.r8i.48xlarge.*, rds.*.sqlserver-ee.db.r8i.4xlarge.*, rds.*.sqlserver-ee.db.r8i.8xlarge.*, rds.*.sqlserver-ee.db.r8i.96xlarge.*, rds.*.sqlserver-ee.db.r8i.xlarge.*, rds.*.sqlserver-ee.db.r8id.12xlarge.*, rds.*.sqlserver-ee.db.r8id.16xlarge.*, rds.*.sqlserver-ee.db.r8id.24xlarge.*, rds.*.sqlserver-ee.db.r8id.2xlarge.*, rds.*.sqlserver-ee.db.r8id.32xlarge.*, rds.*.sqlserver-ee.db.r8id.48xlarge.*, rds.*.sqlserver-ee.db.r8id.4xlarge.*, rds.*.sqlserver-ee.db.r8id.8xlarge.*, rds.*.sqlserver-ee.db.r8id.96xlarge.*, rds.*.sqlserver-ee.db.r8id.xlarge.*, rds.*.sqlserver-ee.db.x2m.16xlarge.*, rds.*.sqlserver-ee.db.x2m.24xlarge.*, rds.*.sqlserver-ee.db.x2m.2xlarge.*, rds.*.sqlserver-ee.db.x2m.32xlarge.*, rds.*.sqlserver-ee.db.x2m.4xlarge.*, rds.*.sqlserver-ee.db.x2m.8xlarge.*, rds.*.sqlserver-ee.db.x2m.xlarge.*, s3.*.storage.DEEP_ARCHIVE.per_gb_month, sns.us-gov-east-1.publish.fifo_per_million, sns.us-gov-west-1.publish.fifo_per_million

</details>

## Region coverage

**All 26 services carry the same 36 standard AWS regions**, GovCloud included; Local Zones, Wavelength Zones and Outposts are excluded. A region block is complete or absent, so a service never half-covers a region.

| Service | Regions | Priced fields (us-east-1) |
|---|---|---|
| `apigateway` | 36 | 9 |
| `athena` | 36 | 2 |
| `bedrock` | 36 | 246 |
| `cloudfront` | 36 | 8 |
| `cloudwatch` | 36 | 9 |
| `cloudwatchlogs` | 36 | 2 |
| `dynamodb` | 36 | 10 |
| `ebs` | 36 | 16 |
| `ec2` | 36 | 1288 |
| `ecs` | 36 | 2 |
| `eks` | 36 | 1 |
| `elasticache` | 36 | 161 |
| `elb` | 36 | 6 |
| `glue` | 36 | 5 |
| `kms` | 36 | 3 |
| `lambda` | 36 | 9 |
| `natgateway` | 36 | 2 |
| `opensearch` | 36 | 239 |
| `rds` | 36 | 1467 |
| `redshift` | 36 | 10 |
| `s3` | 36 | 35 |
| `sagemaker` | 36 | 125 |
| `secretsmanager` | 36 | 2 |
| `sns` | 36 | 2 |
| `sqs` | 36 | 2 |
| `vpc` | 36 | 8 |

<details>
<summary>36 region codes</summary>

```
af-south-1
ap-east-1
ap-east-2
ap-northeast-1
ap-northeast-2
ap-northeast-3
ap-south-1
ap-south-2
ap-southeast-1
ap-southeast-2
ap-southeast-3
ap-southeast-4
ap-southeast-5
ap-southeast-6
ap-southeast-7
ca-central-1
ca-west-1
eu-central-1
eu-central-2
eu-north-1
eu-south-1
eu-south-2
eu-west-1
eu-west-2
eu-west-3
il-central-1
me-central-1
me-south-1
mx-central-1
sa-east-1
us-east-1
us-east-2
us-gov-east-1
us-gov-west-1
us-west-1
us-west-2
```

</details>

A few keys are omitted in individual regions (for example, SNS FIFO in GovCloud). Those exceptions are the region-specific entries in `provenance.omitted` above.

## EC2 platform premiums

An EC2 instance on another operating system or tenancy costs its Linux/Shared `hourly_price` plus one premium from the top-level `platform_premiums`: a per-instance-type delta that is identical in every region where the type is sold, so it is listed once here rather than per region. A type absent from a platform has no rate on it, and CURGen falls back to the Linux rate and records a pricing fallback.

| Instance type | Operating system / tenancy | USD per hour added |
|---|---|---|
| `c1.medium` | Windows / Shared | 0.08 |
| `c1.xlarge` | Windows / Shared | 0.32 |
| `c3.2xlarge` | Windows / Shared | 0.332 |
| `c3.4xlarge` | Windows / Shared | 0.664 |
| `c3.8xlarge` | Windows / Shared | 1.328 |
| `c3.large` | Windows / Shared | 0.083 |
| `c3.xlarge` | Windows / Shared | 0.166 |
| `c4.2xlarge` | Windows / Shared | 0.368 |
| `c4.4xlarge` | Windows / Shared | 0.736 |
| `c4.8xlarge` | Windows / Shared | 1.656 |
| `c4.large` | Windows / Shared | 0.092 |
| `c4.xlarge` | Windows / Shared | 0.184 |
| `c5.12xlarge` | Windows / Shared | 2.208 |
| `c5.18xlarge` | Windows / Shared | 3.312 |
| `c5.24xlarge` | Windows / Shared | 4.416 |
| `c5.2xlarge` | Windows / Shared | 0.368 |
| `c5.4xlarge` | Windows / Shared | 0.736 |
| `c5.9xlarge` | Windows / Shared | 1.656 |
| `c5.large` | Windows / Shared | 0.092 |
| `c5.xlarge` | Windows / Shared | 0.184 |
| `c5a.12xlarge` | Windows / Shared | 2.208 |
| `c5a.16xlarge` | Windows / Shared | 2.944 |
| `c5a.24xlarge` | Windows / Shared | 4.416 |
| `c5a.2xlarge` | Windows / Shared | 0.368 |
| `c5a.4xlarge` | Windows / Shared | 0.736 |
| `c5a.8xlarge` | Windows / Shared | 1.472 |
| `c5a.large` | Windows / Shared | 0.092 |
| `c5a.xlarge` | Windows / Shared | 0.184 |
| `c5ad.12xlarge` | Windows / Shared | 2.208 |
| `c5ad.16xlarge` | Windows / Shared | 2.944 |
| `c5ad.24xlarge` | Windows / Shared | 4.416 |
| `c5ad.2xlarge` | Windows / Shared | 0.368 |
| `c5ad.4xlarge` | Windows / Shared | 0.736 |
| `c5ad.8xlarge` | Windows / Shared | 1.472 |
| `c5ad.large` | Windows / Shared | 0.092 |
| `c5ad.xlarge` | Windows / Shared | 0.184 |
| `c5d.12xlarge` | Windows / Shared | 2.208 |
| `c5d.18xlarge` | Windows / Shared | 3.312 |
| `c5d.24xlarge` | Windows / Shared | 4.416 |
| `c5d.2xlarge` | Windows / Shared | 0.368 |
| `c5d.4xlarge` | Windows / Shared | 0.736 |
| `c5d.9xlarge` | Windows / Shared | 1.656 |
| `c5d.large` | Windows / Shared | 0.092 |
| `c5d.xlarge` | Windows / Shared | 0.184 |
| `c5n.18xlarge` | Windows / Shared | 3.312 |
| `c5n.2xlarge` | Windows / Shared | 0.368 |
| `c5n.4xlarge` | Windows / Shared | 0.736 |
| `c5n.9xlarge` | Windows / Shared | 1.656 |
| `c5n.large` | Windows / Shared | 0.092 |
| `c5n.xlarge` | Windows / Shared | 0.184 |
| `c6a.12xlarge` | Windows / Shared | 2.208 |
| `c6a.16xlarge` | Windows / Shared | 2.944 |
| `c6a.24xlarge` | Windows / Shared | 4.416 |
| `c6a.2xlarge` | Windows / Shared | 0.368 |
| `c6a.32xlarge` | Windows / Shared | 5.888 |
| `c6a.48xlarge` | Windows / Shared | 8.832 |
| `c6a.4xlarge` | Windows / Shared | 0.736 |
| `c6a.8xlarge` | Windows / Shared | 1.472 |
| `c6a.large` | Windows / Shared | 0.092 |
| `c6a.xlarge` | Windows / Shared | 0.184 |
| `c6i.12xlarge` | Windows / Shared | 2.208 |
| `c6i.16xlarge` | Windows / Shared | 2.944 |
| `c6i.24xlarge` | Windows / Shared | 4.416 |
| `c6i.2xlarge` | Windows / Shared | 0.368 |
| `c6i.32xlarge` | Windows / Shared | 5.888 |
| `c6i.4xlarge` | Windows / Shared | 0.736 |
| `c6i.8xlarge` | Windows / Shared | 1.472 |
| `c6i.large` | Windows / Shared | 0.092 |
| `c6i.xlarge` | Windows / Shared | 0.184 |
| `c6id.12xlarge` | Windows / Shared | 2.208 |
| `c6id.16xlarge` | Windows / Shared | 2.944 |
| `c6id.24xlarge` | Windows / Shared | 4.416 |
| `c6id.2xlarge` | Windows / Shared | 0.368 |
| `c6id.32xlarge` | Windows / Shared | 5.888 |
| `c6id.4xlarge` | Windows / Shared | 0.736 |
| `c6id.8xlarge` | Windows / Shared | 1.472 |
| `c6id.large` | Windows / Shared | 0.092 |
| `c6id.xlarge` | Windows / Shared | 0.184 |
| `c6in.12xlarge` | Windows / Shared | 2.208 |
| `c6in.16xlarge` | Windows / Shared | 2.944 |
| `c6in.24xlarge` | Windows / Shared | 4.416 |
| `c6in.2xlarge` | Windows / Shared | 0.368 |
| `c6in.32xlarge` | Windows / Shared | 5.888 |
| `c6in.4xlarge` | Windows / Shared | 0.736 |
| `c6in.8xlarge` | Windows / Shared | 1.472 |
| `c6in.large` | Windows / Shared | 0.092 |
| `c6in.xlarge` | Windows / Shared | 0.184 |
| `c7a.12xlarge` | Windows / Shared | 2.208 |
| `c7a.16xlarge` | Windows / Shared | 2.944 |
| `c7a.24xlarge` | Windows / Shared | 4.416 |
| `c7a.2xlarge` | Windows / Shared | 0.368 |
| `c7a.32xlarge` | Windows / Shared | 5.888 |
| `c7a.48xlarge` | Windows / Shared | 8.832 |
| `c7a.4xlarge` | Windows / Shared | 0.736 |
| `c7a.8xlarge` | Windows / Shared | 1.472 |
| `c7a.large` | Windows / Shared | 0.092 |
| `c7a.medium` | Windows / Shared | 0.046 |
| `c7a.xlarge` | Windows / Shared | 0.184 |
| `c7i-flex.12xlarge` | Windows / Shared | 2.208 |
| `c7i-flex.16xlarge` | Windows / Shared | 2.944 |
| `c7i-flex.2xlarge` | Windows / Shared | 0.3496 |
| `c7i-flex.4xlarge` | Windows / Shared | 0.6992 |
| `c7i-flex.8xlarge` | Windows / Shared | 1.3984 |
| `c7i-flex.large` | Windows / Shared | 0.0874 |
| `c7i-flex.xlarge` | Windows / Shared | 0.1748 |
| `c7i.12xlarge` | Windows / Shared | 2.208 |
| `c7i.16xlarge` | Windows / Shared | 2.944 |
| `c7i.24xlarge` | Windows / Shared | 4.416 |
| `c7i.2xlarge` | Windows / Shared | 0.368 |
| `c7i.48xlarge` | Windows / Shared | 8.832 |
| `c7i.4xlarge` | Windows / Shared | 0.736 |
| `c7i.8xlarge` | Windows / Shared | 1.472 |
| `c7i.large` | Windows / Shared | 0.092 |
| `c7i.xlarge` | Windows / Shared | 0.184 |
| `c8a.12xlarge` | Windows / Shared | 2.208 |
| `c8a.16xlarge` | Windows / Shared | 2.944 |
| `c8a.24xlarge` | Windows / Shared | 4.416 |
| `c8a.2xlarge` | Windows / Shared | 0.368 |
| `c8a.48xlarge` | Windows / Shared | 8.832 |
| `c8a.4xlarge` | Windows / Shared | 0.736 |
| `c8a.8xlarge` | Windows / Shared | 1.472 |
| `c8a.large` | Windows / Shared | 0.092 |
| `c8a.medium` | Windows / Shared | 0.046 |
| `c8a.xlarge` | Windows / Shared | 0.184 |
| `c8i-flex.12xlarge` | Windows / Shared | 2.0976 |
| `c8i-flex.16xlarge` | Windows / Shared | 2.7968 |
| `c8i-flex.2xlarge` | Windows / Shared | 0.3496 |
| `c8i-flex.4xlarge` | Windows / Shared | 0.6992 |
| `c8i-flex.8xlarge` | Windows / Shared | 1.3984 |
| `c8i-flex.large` | Windows / Shared | 0.0874 |
| `c8i-flex.xlarge` | Windows / Shared | 0.1748 |
| `c8i.12xlarge` | Windows / Shared | 2.208 |
| `c8i.16xlarge` | Windows / Shared | 2.944 |
| `c8i.24xlarge` | Windows / Shared | 4.416 |
| `c8i.2xlarge` | Windows / Shared | 0.368 |
| `c8i.32xlarge` | Windows / Shared | 5.888 |
| `c8i.48xlarge` | Windows / Shared | 8.832 |
| `c8i.4xlarge` | Windows / Shared | 0.736 |
| `c8i.8xlarge` | Windows / Shared | 1.472 |
| `c8i.96xlarge` | Windows / Shared | 17.664 |
| `c8i.large` | Windows / Shared | 0.092 |
| `c8i.xlarge` | Windows / Shared | 0.184 |
| `c8ib.12xlarge` | Windows / Shared | 2.208 |
| `c8ib.16xlarge` | Windows / Shared | 2.944 |
| `c8ib.24xlarge` | Windows / Shared | 4.416 |
| `c8ib.2xlarge` | Windows / Shared | 0.368 |
| `c8ib.32xlarge` | Windows / Shared | 5.888 |
| `c8ib.48xlarge` | Windows / Shared | 8.832 |
| `c8ib.4xlarge` | Windows / Shared | 0.736 |
| `c8ib.8xlarge` | Windows / Shared | 1.472 |
| `c8ib.96xlarge` | Windows / Shared | 17.664 |
| `c8ib.large` | Windows / Shared | 0.092 |
| `c8ib.xlarge` | Windows / Shared | 0.184 |
| `c8id.12xlarge` | Windows / Shared | 2.208 |
| `c8id.16xlarge` | Windows / Shared | 2.944 |
| `c8id.24xlarge` | Windows / Shared | 4.416 |
| `c8id.2xlarge` | Windows / Shared | 0.368 |
| `c8id.32xlarge` | Windows / Shared | 5.888 |
| `c8id.48xlarge` | Windows / Shared | 8.832 |
| `c8id.4xlarge` | Windows / Shared | 0.736 |
| `c8id.8xlarge` | Windows / Shared | 1.472 |
| `c8id.96xlarge` | Windows / Shared | 17.664 |
| `c8id.large` | Windows / Shared | 0.092 |
| `c8id.xlarge` | Windows / Shared | 0.184 |
| `c8in.12xlarge` | Windows / Shared | 2.208 |
| `c8in.16xlarge` | Windows / Shared | 2.944 |
| `c8in.24xlarge` | Windows / Shared | 4.416 |
| `c8in.2xlarge` | Windows / Shared | 0.368 |
| `c8in.32xlarge` | Windows / Shared | 5.888 |
| `c8in.48xlarge` | Windows / Shared | 8.832 |
| `c8in.4xlarge` | Windows / Shared | 0.736 |
| `c8in.8xlarge` | Windows / Shared | 1.472 |
| `c8in.96xlarge` | Windows / Shared | 17.664 |
| `c8in.large` | Windows / Shared | 0.092 |
| `c8in.xlarge` | Windows / Shared | 0.184 |
| `c8ine.12xlarge` | Windows / Shared | 2.208 |
| `c8ine.2xlarge` | Windows / Shared | 0.368 |
| `c8ine.4xlarge` | Windows / Shared | 0.736 |
| `c8ine.8xlarge` | Windows / Shared | 1.472 |
| `c8ine.large` | Windows / Shared | 0.092 |
| `c8ine.xlarge` | Windows / Shared | 0.184 |
| `cc2.8xlarge` | Windows / Shared | 0.32 |
| `cr1.8xlarge` | Windows / Shared | 0.331 |
| `d2.2xlarge` | Windows / Shared | 0.368 |
| `d2.4xlarge` | Windows / Shared | 0.736 |
| `d2.8xlarge` | Windows / Shared | 1.656 |
| `d2.xlarge` | Windows / Shared | 0.184 |
| `d3.2xlarge` | Windows / Shared | 0.368 |
| `d3.4xlarge` | Windows / Shared | 0.736 |
| `d3.8xlarge` | Windows / Shared | 1.472 |
| `d3.xlarge` | Windows / Shared | 0.184 |
| `d3en.12xlarge` | Windows / Shared | 2.208 |
| `d3en.2xlarge` | Windows / Shared | 0.368 |
| `d3en.4xlarge` | Windows / Shared | 0.736 |
| `d3en.6xlarge` | Windows / Shared | 1.104 |
| `d3en.8xlarge` | Windows / Shared | 1.472 |
| `d3en.xlarge` | Windows / Shared | 0.184 |
| `g2.2xlarge` | Windows / Shared | 0.117 |
| `g2.8xlarge` | Windows / Shared | 0.278 |
| `g3.16xlarge` | Windows / Shared | 2.944 |
| `g3.4xlarge` | Windows / Shared | 0.736 |
| `g3.8xlarge` | Windows / Shared | 1.472 |
| `g3s.xlarge` | Windows / Shared | 0.184 |
| `g4ad.16xlarge` | Windows / Shared | 2.944 |
| `g4ad.2xlarge` | Windows / Shared | 0.368 |
| `g4ad.4xlarge` | Windows / Shared | 0.736 |
| `g4ad.8xlarge` | Windows / Shared | 1.472 |
| `g4ad.xlarge` | Windows / Shared | 0.184 |
| `g4dn.12xlarge` | Windows / Shared | 2.208 |
| `g4dn.16xlarge` | Windows / Shared | 2.944 |
| `g4dn.2xlarge` | Windows / Shared | 0.368 |
| `g4dn.4xlarge` | Windows / Shared | 0.736 |
| `g4dn.8xlarge` | Windows / Shared | 1.472 |
| `g4dn.xlarge` | Windows / Shared | 0.184 |
| `g5.12xlarge` | Windows / Shared | 2.208 |
| `g5.16xlarge` | Windows / Shared | 2.944 |
| `g5.24xlarge` | Windows / Shared | 4.416 |
| `g5.2xlarge` | Windows / Shared | 0.368 |
| `g5.48xlarge` | Windows / Shared | 8.832 |
| `g5.4xlarge` | Windows / Shared | 0.736 |
| `g5.8xlarge` | Windows / Shared | 1.472 |
| `g5.xlarge` | Windows / Shared | 0.184 |
| `g6.12xlarge` | Windows / Shared | 2.208 |
| `g6.16xlarge` | Windows / Shared | 2.944 |
| `g6.24xlarge` | Windows / Shared | 4.416 |
| `g6.2xlarge` | Windows / Shared | 0.368 |
| `g6.48xlarge` | Windows / Shared | 8.832 |
| `g6.4xlarge` | Windows / Shared | 0.736 |
| `g6.8xlarge` | Windows / Shared | 1.472 |
| `g6.xlarge` | Windows / Shared | 0.184 |
| `g6e.12xlarge` | Windows / Shared | 2.208 |
| `g6e.16xlarge` | Windows / Shared | 2.944 |
| `g6e.24xlarge` | Windows / Shared | 4.416 |
| `g6e.2xlarge` | Windows / Shared | 0.368 |
| `g6e.48xlarge` | Windows / Shared | 8.832 |
| `g6e.4xlarge` | Windows / Shared | 0.736 |
| `g6e.8xlarge` | Windows / Shared | 1.472 |
| `g6e.xlarge` | Windows / Shared | 0.184 |
| `g6f.2xlarge` | Windows / Shared | 0.368 |
| `g6f.4xlarge` | Windows / Shared | 0.736 |
| `g6f.large` | Windows / Shared | 0.092 |
| `g6f.xlarge` | Windows / Shared | 0.184 |
| `g7.12xlarge` | Windows / Shared | 2.208 |
| `g7.24xlarge` | Windows / Shared | 4.416 |
| `g7.2xlarge` | Windows / Shared | 0.368 |
| `g7.48xlarge` | Windows / Shared | 8.832 |
| `g7.4xlarge` | Windows / Shared | 0.736 |
| `g7.8xlarge` | Windows / Shared | 1.472 |
| `g7e.12xlarge` | Windows / Shared | 2.208 |
| `g7e.24xlarge` | Windows / Shared | 4.416 |
| `g7e.2xlarge` | Windows / Shared | 0.368 |
| `g7e.48xlarge` | Windows / Shared | 8.832 |
| `g7e.4xlarge` | Windows / Shared | 0.736 |
| `g7e.8xlarge` | Windows / Shared | 1.472 |
| `gr6.4xlarge` | Windows / Shared | 0.736 |
| `gr6.8xlarge` | Windows / Shared | 1.472 |
| `gr6f.4xlarge` | Windows / Shared | 0.736 |
| `h1.16xlarge` | Windows / Shared | 2.944 |
| `h1.2xlarge` | Windows / Shared | 0.368 |
| `h1.4xlarge` | Windows / Shared | 0.736 |
| `h1.8xlarge` | Windows / Shared | 1.472 |
| `hpc6a.48xlarge` | Windows / Shared | 4.416 |
| `hpc6id.32xlarge` | Windows / Shared | 2.944 |
| `hpc7a.12xlarge` | Windows / Shared | 1.104 |
| `hpc7a.24xlarge` | Windows / Shared | 2.208 |
| `hpc7a.48xlarge` | Windows / Shared | 4.416 |
| `hpc7a.96xlarge` | Windows / Shared | 8.832 |
| `hpc8a.96xlarge` | Windows / Shared | 8.832 |
| `hs1.8xlarge` | Windows / Shared | 0.606 |
| `i2.2xlarge` | Windows / Shared | 0.241 |
| `i2.4xlarge` | Windows / Shared | 0.481 |
| `i2.8xlarge` | Windows / Shared | 0.962 |
| `i2.xlarge` | Windows / Shared | 0.12 |
| `i3.16xlarge` | Windows / Shared | 2.944 |
| `i3.2xlarge` | Windows / Shared | 0.368 |
| `i3.4xlarge` | Windows / Shared | 0.736 |
| `i3.8xlarge` | Windows / Shared | 1.472 |
| `i3.large` | Windows / Shared | 0.092 |
| `i3.xlarge` | Windows / Shared | 0.184 |
| `i3en.12xlarge` | Windows / Shared | 2.208 |
| `i3en.24xlarge` | Windows / Shared | 4.416 |
| `i3en.2xlarge` | Windows / Shared | 0.368 |
| `i3en.3xlarge` | Windows / Shared | 0.552 |
| `i3en.6xlarge` | Windows / Shared | 1.104 |
| `i3en.large` | Windows / Shared | 0.092 |
| `i3en.xlarge` | Windows / Shared | 0.184 |
| `i3p.16xlarge` | Windows / Shared | 2.944 |
| `i4i.12xlarge` | Windows / Shared | 2.208 |
| `i4i.16xlarge` | Windows / Shared | 2.944 |
| `i4i.24xlarge` | Windows / Shared | 4.416 |
| `i4i.2xlarge` | Windows / Shared | 0.368 |
| `i4i.32xlarge` | Windows / Shared | 5.888 |
| `i4i.4xlarge` | Windows / Shared | 0.736 |
| `i4i.8xlarge` | Windows / Shared | 1.472 |
| `i4i.large` | Windows / Shared | 0.092 |
| `i4i.xlarge` | Windows / Shared | 0.184 |
| `i7i.12xlarge` | Windows / Shared | 2.208 |
| `i7i.16xlarge` | Windows / Shared | 2.944 |
| `i7i.24xlarge` | Windows / Shared | 4.416 |
| `i7i.2xlarge` | Windows / Shared | 0.368 |
| `i7i.48xlarge` | Windows / Shared | 8.832 |
| `i7i.4xlarge` | Windows / Shared | 0.736 |
| `i7i.8xlarge` | Windows / Shared | 1.472 |
| `i7i.large` | Windows / Shared | 0.092 |
| `i7i.xlarge` | Windows / Shared | 0.184 |
| `i7ie.12xlarge` | Windows / Shared | 2.208 |
| `i7ie.18xlarge` | Windows / Shared | 3.312 |
| `i7ie.24xlarge` | Windows / Shared | 4.416 |
| `i7ie.2xlarge` | Windows / Shared | 0.368 |
| `i7ie.3xlarge` | Windows / Shared | 0.552 |
| `i7ie.48xlarge` | Windows / Shared | 8.832 |
| `i7ie.6xlarge` | Windows / Shared | 1.104 |
| `i7ie.large` | Windows / Shared | 0.092 |
| `i7ie.xlarge` | Windows / Shared | 0.184 |
| `m1.large` | Windows / Shared | 0.124 |
| `m1.medium` | Windows / Shared | 0.062 |
| `m1.small` | Windows / Shared | 0.031 |
| `m1.xlarge` | Windows / Shared | 0.248 |
| `m2.2xlarge` | Windows / Shared | 0.2 |
| `m2.4xlarge` | Windows / Shared | 0.4 |
| `m2.xlarge` | Windows / Shared | 0.1 |
| `m3.2xlarge` | Windows / Shared | 0.504 |
| `m3.large` | Windows / Shared | 0.126 |
| `m3.medium` | Windows / Shared | 0.063 |
| `m3.xlarge` | Windows / Shared | 0.252 |
| `m4.10xlarge` | Windows / Shared | 1.84 |
| `m4.16xlarge` | Windows / Shared | 2.944 |
| `m4.2xlarge` | Windows / Shared | 0.368 |
| `m4.4xlarge` | Windows / Shared | 0.736 |
| `m4.large` | Windows / Shared | 0.092 |
| `m4.xlarge` | Windows / Shared | 0.184 |
| `m5.12xlarge` | Windows / Shared | 2.208 |
| `m5.16xlarge` | Windows / Shared | 2.944 |
| `m5.24xlarge` | Windows / Shared | 4.416 |
| `m5.2xlarge` | Windows / Shared | 0.368 |
| `m5.4xlarge` | Windows / Shared | 0.736 |
| `m5.8xlarge` | Windows / Shared | 1.472 |
| `m5.large` | Windows / Shared | 0.092 |
| `m5.xlarge` | Windows / Shared | 0.184 |
| `m5a.12xlarge` | Windows / Shared | 2.208 |
| `m5a.16xlarge` | Windows / Shared | 2.944 |
| `m5a.24xlarge` | Windows / Shared | 4.416 |
| `m5a.2xlarge` | Windows / Shared | 0.368 |
| `m5a.4xlarge` | Windows / Shared | 0.736 |
| `m5a.8xlarge` | Windows / Shared | 1.472 |
| `m5a.large` | Windows / Shared | 0.092 |
| `m5a.xlarge` | Windows / Shared | 0.184 |
| `m5ad.12xlarge` | Windows / Shared | 2.208 |
| `m5ad.16xlarge` | Windows / Shared | 2.944 |
| `m5ad.24xlarge` | Windows / Shared | 4.416 |
| `m5ad.2xlarge` | Windows / Shared | 0.368 |
| `m5ad.4xlarge` | Windows / Shared | 0.736 |
| `m5ad.8xlarge` | Windows / Shared | 1.472 |
| `m5ad.large` | Windows / Shared | 0.092 |
| `m5ad.xlarge` | Windows / Shared | 0.184 |
| `m5d.12xlarge` | Windows / Shared | 2.208 |
| `m5d.16xlarge` | Windows / Shared | 2.944 |
| `m5d.24xlarge` | Windows / Shared | 4.416 |
| `m5d.2xlarge` | Windows / Shared | 0.368 |
| `m5d.4xlarge` | Windows / Shared | 0.736 |
| `m5d.8xlarge` | Windows / Shared | 1.472 |
| `m5d.large` | Windows / Shared | 0.092 |
| `m5d.xlarge` | Windows / Shared | 0.184 |
| `m5dn.12xlarge` | Windows / Shared | 2.208 |
| `m5dn.16xlarge` | Windows / Shared | 2.944 |
| `m5dn.24xlarge` | Windows / Shared | 4.416 |
| `m5dn.2xlarge` | Windows / Shared | 0.368 |
| `m5dn.4xlarge` | Windows / Shared | 0.736 |
| `m5dn.8xlarge` | Windows / Shared | 1.472 |
| `m5dn.large` | Windows / Shared | 0.092 |
| `m5dn.xlarge` | Windows / Shared | 0.184 |
| `m5n.12xlarge` | Windows / Shared | 2.208 |
| `m5n.16xlarge` | Windows / Shared | 2.944 |
| `m5n.24xlarge` | Windows / Shared | 4.416 |
| `m5n.2xlarge` | Windows / Shared | 0.368 |
| `m5n.4xlarge` | Windows / Shared | 0.736 |
| `m5n.8xlarge` | Windows / Shared | 1.472 |
| `m5n.large` | Windows / Shared | 0.092 |
| `m5n.xlarge` | Windows / Shared | 0.184 |
| `m5zn.12xlarge` | Windows / Shared | 2.208 |
| `m5zn.2xlarge` | Windows / Shared | 0.368 |
| `m5zn.3xlarge` | Windows / Shared | 0.552 |
| `m5zn.6xlarge` | Windows / Shared | 1.104 |
| `m5zn.large` | Windows / Shared | 0.092 |
| `m5zn.xlarge` | Windows / Shared | 0.184 |
| `m6a.12xlarge` | Windows / Shared | 2.208 |
| `m6a.16xlarge` | Windows / Shared | 2.944 |
| `m6a.24xlarge` | Windows / Shared | 4.416 |
| `m6a.2xlarge` | Windows / Shared | 0.368 |
| `m6a.32xlarge` | Windows / Shared | 5.888 |
| `m6a.48xlarge` | Windows / Shared | 8.832 |
| `m6a.4xlarge` | Windows / Shared | 0.736 |
| `m6a.8xlarge` | Windows / Shared | 1.472 |
| `m6a.large` | Windows / Shared | 0.092 |
| `m6a.xlarge` | Windows / Shared | 0.184 |
| `m6i.12xlarge` | Windows / Shared | 2.208 |
| `m6i.16xlarge` | Windows / Shared | 2.944 |
| `m6i.24xlarge` | Windows / Shared | 4.416 |
| `m6i.2xlarge` | Windows / Shared | 0.368 |
| `m6i.32xlarge` | Windows / Shared | 5.888 |
| `m6i.4xlarge` | Windows / Shared | 0.736 |
| `m6i.8xlarge` | Windows / Shared | 1.472 |
| `m6i.large` | Windows / Shared | 0.092 |
| `m6i.xlarge` | Windows / Shared | 0.184 |
| `m6id.12xlarge` | Windows / Shared | 2.208 |
| `m6id.16xlarge` | Windows / Shared | 2.944 |
| `m6id.24xlarge` | Windows / Shared | 4.416 |
| `m6id.2xlarge` | Windows / Shared | 0.368 |
| `m6id.32xlarge` | Windows / Shared | 5.888 |
| `m6id.4xlarge` | Windows / Shared | 0.736 |
| `m6id.8xlarge` | Windows / Shared | 1.472 |
| `m6id.large` | Windows / Shared | 0.092 |
| `m6id.xlarge` | Windows / Shared | 0.184 |
| `m6idn.12xlarge` | Windows / Shared | 2.208 |
| `m6idn.16xlarge` | Windows / Shared | 2.944 |
| `m6idn.24xlarge` | Windows / Shared | 4.416 |
| `m6idn.2xlarge` | Windows / Shared | 0.368 |
| `m6idn.32xlarge` | Windows / Shared | 5.888 |
| `m6idn.4xlarge` | Windows / Shared | 0.736 |
| `m6idn.8xlarge` | Windows / Shared | 1.472 |
| `m6idn.large` | Windows / Shared | 0.092 |
| `m6idn.xlarge` | Windows / Shared | 0.184 |
| `m6in.12xlarge` | Windows / Shared | 2.208 |
| `m6in.16xlarge` | Windows / Shared | 2.944 |
| `m6in.24xlarge` | Windows / Shared | 4.416 |
| `m6in.2xlarge` | Windows / Shared | 0.368 |
| `m6in.32xlarge` | Windows / Shared | 5.888 |
| `m6in.4xlarge` | Windows / Shared | 0.736 |
| `m6in.8xlarge` | Windows / Shared | 1.472 |
| `m6in.large` | Windows / Shared | 0.092 |
| `m6in.xlarge` | Windows / Shared | 0.184 |
| `m7a.12xlarge` | Windows / Shared | 2.208 |
| `m7a.16xlarge` | Windows / Shared | 2.944 |
| `m7a.24xlarge` | Windows / Shared | 4.416 |
| `m7a.2xlarge` | Windows / Shared | 0.368 |
| `m7a.32xlarge` | Windows / Shared | 5.888 |
| `m7a.48xlarge` | Windows / Shared | 8.832 |
| `m7a.4xlarge` | Windows / Shared | 0.736 |
| `m7a.8xlarge` | Windows / Shared | 1.472 |
| `m7a.large` | Windows / Shared | 0.092 |
| `m7a.medium` | Windows / Shared | 0.046 |
| `m7a.xlarge` | Windows / Shared | 0.184 |
| `m7i-flex.12xlarge` | Windows / Shared | 2.208 |
| `m7i-flex.16xlarge` | Windows / Shared | 2.944 |
| `m7i-flex.2xlarge` | Windows / Shared | 0.3496 |
| `m7i-flex.4xlarge` | Windows / Shared | 0.6992 |
| `m7i-flex.8xlarge` | Windows / Shared | 1.3984 |
| `m7i-flex.large` | Windows / Shared | 0.0874 |
| `m7i-flex.xlarge` | Windows / Shared | 0.1748 |
| `m7i.12xlarge` | Windows / Shared | 2.208 |
| `m7i.16xlarge` | Windows / Shared | 2.944 |
| `m7i.24xlarge` | Windows / Shared | 4.416 |
| `m7i.2xlarge` | Windows / Shared | 0.368 |
| `m7i.48xlarge` | Windows / Shared | 8.832 |
| `m7i.4xlarge` | Windows / Shared | 0.736 |
| `m7i.8xlarge` | Windows / Shared | 1.472 |
| `m7i.large` | Windows / Shared | 0.092 |
| `m7i.xlarge` | Windows / Shared | 0.184 |
| `m8a.12xlarge` | Windows / Shared | 2.208 |
| `m8a.16xlarge` | Windows / Shared | 2.944 |
| `m8a.24xlarge` | Windows / Shared | 4.416 |
| `m8a.2xlarge` | Windows / Shared | 0.368 |
| `m8a.48xlarge` | Windows / Shared | 8.832 |
| `m8a.4xlarge` | Windows / Shared | 0.736 |
| `m8a.8xlarge` | Windows / Shared | 1.472 |
| `m8a.large` | Windows / Shared | 0.092 |
| `m8a.medium` | Windows / Shared | 0.046 |
| `m8a.xlarge` | Windows / Shared | 0.184 |
| `m8azn.12xlarge` | Windows / Shared | 2.208 |
| `m8azn.24xlarge` | Windows / Shared | 4.416 |
| `m8azn.3xlarge` | Windows / Shared | 0.552 |
| `m8azn.6xlarge` | Windows / Shared | 1.104 |
| `m8azn.large` | Windows / Shared | 0.092 |
| `m8azn.medium` | Windows / Shared | 0.046 |
| `m8azn.xlarge` | Windows / Shared | 0.184 |
| `m8i-flex.12xlarge` | Windows / Shared | 2.0976 |
| `m8i-flex.16xlarge` | Windows / Shared | 2.7968 |
| `m8i-flex.2xlarge` | Windows / Shared | 0.3496 |
| `m8i-flex.4xlarge` | Windows / Shared | 0.6992 |
| `m8i-flex.8xlarge` | Windows / Shared | 1.3984 |
| `m8i-flex.large` | Windows / Shared | 0.0874 |
| `m8i-flex.xlarge` | Windows / Shared | 0.1748 |
| `m8i.12xlarge` | Windows / Shared | 2.208 |
| `m8i.16xlarge` | Windows / Shared | 2.944 |
| `m8i.24xlarge` | Windows / Shared | 4.416 |
| `m8i.2xlarge` | Windows / Shared | 0.368 |
| `m8i.32xlarge` | Windows / Shared | 5.888 |
| `m8i.48xlarge` | Windows / Shared | 8.832 |
| `m8i.4xlarge` | Windows / Shared | 0.736 |
| `m8i.8xlarge` | Windows / Shared | 1.472 |
| `m8i.96xlarge` | Windows / Shared | 17.664 |
| `m8i.large` | Windows / Shared | 0.092 |
| `m8i.xlarge` | Windows / Shared | 0.184 |
| `m8ib.12xlarge` | Windows / Shared | 2.208 |
| `m8ib.16xlarge` | Windows / Shared | 2.944 |
| `m8ib.24xlarge` | Windows / Shared | 4.416 |
| `m8ib.2xlarge` | Windows / Shared | 0.368 |
| `m8ib.32xlarge` | Windows / Shared | 5.888 |
| `m8ib.48xlarge` | Windows / Shared | 8.832 |
| `m8ib.4xlarge` | Windows / Shared | 0.736 |
| `m8ib.8xlarge` | Windows / Shared | 1.472 |
| `m8ib.96xlarge` | Windows / Shared | 17.664 |
| `m8ib.large` | Windows / Shared | 0.092 |
| `m8ib.xlarge` | Windows / Shared | 0.184 |
| `m8id.12xlarge` | Windows / Shared | 2.208 |
| `m8id.16xlarge` | Windows / Shared | 2.944 |
| `m8id.24xlarge` | Windows / Shared | 4.416 |
| `m8id.2xlarge` | Windows / Shared | 0.368 |
| `m8id.32xlarge` | Windows / Shared | 5.888 |
| `m8id.48xlarge` | Windows / Shared | 8.832 |
| `m8id.4xlarge` | Windows / Shared | 0.736 |
| `m8id.8xlarge` | Windows / Shared | 1.472 |
| `m8id.96xlarge` | Windows / Shared | 17.664 |
| `m8id.large` | Windows / Shared | 0.092 |
| `m8id.xlarge` | Windows / Shared | 0.184 |
| `m8idb.12xlarge` | Windows / Shared | 2.208 |
| `m8idb.16xlarge` | Windows / Shared | 2.944 |
| `m8idb.24xlarge` | Windows / Shared | 4.416 |
| `m8idb.2xlarge` | Windows / Shared | 0.368 |
| `m8idb.32xlarge` | Windows / Shared | 5.888 |
| `m8idb.48xlarge` | Windows / Shared | 8.832 |
| `m8idb.4xlarge` | Windows / Shared | 0.736 |
| `m8idb.8xlarge` | Windows / Shared | 1.472 |
| `m8idb.96xlarge` | Windows / Shared | 17.664 |
| `m8idb.large` | Windows / Shared | 0.092 |
| `m8idb.xlarge` | Windows / Shared | 0.184 |
| `m8idn.12xlarge` | Windows / Shared | 2.208 |
| `m8idn.16xlarge` | Windows / Shared | 2.944 |
| `m8idn.24xlarge` | Windows / Shared | 4.416 |
| `m8idn.2xlarge` | Windows / Shared | 0.368 |
| `m8idn.32xlarge` | Windows / Shared | 5.888 |
| `m8idn.48xlarge` | Windows / Shared | 8.832 |
| `m8idn.4xlarge` | Windows / Shared | 0.736 |
| `m8idn.8xlarge` | Windows / Shared | 1.472 |
| `m8idn.96xlarge` | Windows / Shared | 17.664 |
| `m8idn.large` | Windows / Shared | 0.092 |
| `m8idn.xlarge` | Windows / Shared | 0.184 |
| `m8in.12xlarge` | Windows / Shared | 2.208 |
| `m8in.16xlarge` | Windows / Shared | 2.944 |
| `m8in.24xlarge` | Windows / Shared | 4.416 |
| `m8in.2xlarge` | Windows / Shared | 0.368 |
| `m8in.32xlarge` | Windows / Shared | 5.888 |
| `m8in.48xlarge` | Windows / Shared | 8.832 |
| `m8in.4xlarge` | Windows / Shared | 0.736 |
| `m8in.8xlarge` | Windows / Shared | 1.472 |
| `m8in.96xlarge` | Windows / Shared | 17.664 |
| `m8in.large` | Windows / Shared | 0.092 |
| `m8in.xlarge` | Windows / Shared | 0.184 |
| `m8ine.12xlarge` | Windows / Shared | 2.208 |
| `m8ine.2xlarge` | Windows / Shared | 0.368 |
| `m8ine.4xlarge` | Windows / Shared | 0.736 |
| `m8ine.8xlarge` | Windows / Shared | 1.472 |
| `m8ine.large` | Windows / Shared | 0.092 |
| `m8ine.xlarge` | Windows / Shared | 0.184 |
| `p2.16xlarge` | Windows / Shared | 2.944 |
| `p2.8xlarge` | Windows / Shared | 1.472 |
| `p2.xlarge` | Windows / Shared | 0.184 |
| `p3.16xlarge` | Windows / Shared | 2.944 |
| `p3.2xlarge` | Windows / Shared | 0.368 |
| `p3.8xlarge` | Windows / Shared | 1.472 |
| `p3dn.24xlarge` | Windows / Shared | 4.416 |
| `p5.4xlarge` | Windows / Shared | 0.736 |
| `r3.2xlarge` | Windows / Shared | 0.38 |
| `r3.4xlarge` | Windows / Shared | 0.614 |
| `r3.8xlarge` | Windows / Shared | 0.84 |
| `r3.large` | Windows / Shared | 0.125 |
| `r3.xlarge` | Windows / Shared | 0.25 |
| `r4.16xlarge` | Windows / Shared | 2.944 |
| `r4.2xlarge` | Windows / Shared | 0.368 |
| `r4.4xlarge` | Windows / Shared | 0.736 |
| `r4.8xlarge` | Windows / Shared | 1.472 |
| `r4.large` | Windows / Shared | 0.092 |
| `r4.xlarge` | Windows / Shared | 0.184 |
| `r5.12xlarge` | Windows / Shared | 2.208 |
| `r5.16xlarge` | Windows / Shared | 2.944 |
| `r5.24xlarge` | Windows / Shared | 4.416 |
| `r5.2xlarge` | Windows / Shared | 0.368 |
| `r5.4xlarge` | Windows / Shared | 0.736 |
| `r5.8xlarge` | Windows / Shared | 1.472 |
| `r5.large` | Windows / Shared | 0.092 |
| `r5.xlarge` | Windows / Shared | 0.184 |
| `r5a.12xlarge` | Windows / Shared | 2.208 |
| `r5a.16xlarge` | Windows / Shared | 2.944 |
| `r5a.24xlarge` | Windows / Shared | 4.416 |
| `r5a.2xlarge` | Windows / Shared | 0.368 |
| `r5a.4xlarge` | Windows / Shared | 0.736 |
| `r5a.8xlarge` | Windows / Shared | 1.472 |
| `r5a.large` | Windows / Shared | 0.092 |
| `r5a.xlarge` | Windows / Shared | 0.184 |
| `r5ad.12xlarge` | Windows / Shared | 2.208 |
| `r5ad.16xlarge` | Windows / Shared | 2.944 |
| `r5ad.24xlarge` | Windows / Shared | 4.416 |
| `r5ad.2xlarge` | Windows / Shared | 0.368 |
| `r5ad.4xlarge` | Windows / Shared | 0.736 |
| `r5ad.8xlarge` | Windows / Shared | 1.472 |
| `r5ad.large` | Windows / Shared | 0.092 |
| `r5ad.xlarge` | Windows / Shared | 0.184 |
| `r5b.12xlarge` | Windows / Shared | 2.208 |
| `r5b.16xlarge` | Windows / Shared | 2.944 |
| `r5b.24xlarge` | Windows / Shared | 4.416 |
| `r5b.2xlarge` | Windows / Shared | 0.368 |
| `r5b.4xlarge` | Windows / Shared | 0.736 |
| `r5b.8xlarge` | Windows / Shared | 1.472 |
| `r5b.large` | Windows / Shared | 0.092 |
| `r5b.xlarge` | Windows / Shared | 0.184 |
| `r5d.12xlarge` | Windows / Shared | 2.208 |
| `r5d.16xlarge` | Windows / Shared | 2.944 |
| `r5d.24xlarge` | Windows / Shared | 4.416 |
| `r5d.2xlarge` | Windows / Shared | 0.368 |
| `r5d.4xlarge` | Windows / Shared | 0.736 |
| `r5d.8xlarge` | Windows / Shared | 1.472 |
| `r5d.large` | Windows / Shared | 0.092 |
| `r5d.xlarge` | Windows / Shared | 0.184 |
| `r5dn.12xlarge` | Windows / Shared | 2.208 |
| `r5dn.16xlarge` | Windows / Shared | 2.944 |
| `r5dn.24xlarge` | Windows / Shared | 4.416 |
| `r5dn.2xlarge` | Windows / Shared | 0.368 |
| `r5dn.4xlarge` | Windows / Shared | 0.736 |
| `r5dn.8xlarge` | Windows / Shared | 1.472 |
| `r5dn.large` | Windows / Shared | 0.092 |
| `r5dn.xlarge` | Windows / Shared | 0.184 |
| `r5n.12xlarge` | Windows / Shared | 2.208 |
| `r5n.16xlarge` | Windows / Shared | 2.944 |
| `r5n.24xlarge` | Windows / Shared | 4.416 |
| `r5n.2xlarge` | Windows / Shared | 0.368 |
| `r5n.4xlarge` | Windows / Shared | 0.736 |
| `r5n.8xlarge` | Windows / Shared | 1.472 |
| `r5n.large` | Windows / Shared | 0.092 |
| `r5n.xlarge` | Windows / Shared | 0.184 |
| `r6a.12xlarge` | Windows / Shared | 2.208 |
| `r6a.16xlarge` | Windows / Shared | 2.944 |
| `r6a.24xlarge` | Windows / Shared | 4.416 |
| `r6a.2xlarge` | Windows / Shared | 0.368 |
| `r6a.32xlarge` | Windows / Shared | 5.888 |
| `r6a.48xlarge` | Windows / Shared | 8.832 |
| `r6a.4xlarge` | Windows / Shared | 0.736 |
| `r6a.8xlarge` | Windows / Shared | 1.472 |
| `r6a.large` | Windows / Shared | 0.092 |
| `r6a.xlarge` | Windows / Shared | 0.184 |
| `r6i.12xlarge` | Windows / Shared | 2.208 |
| `r6i.16xlarge` | Windows / Shared | 2.944 |
| `r6i.24xlarge` | Windows / Shared | 4.416 |
| `r6i.2xlarge` | Windows / Shared | 0.368 |
| `r6i.32xlarge` | Windows / Shared | 5.888 |
| `r6i.4xlarge` | Windows / Shared | 0.736 |
| `r6i.8xlarge` | Windows / Shared | 1.472 |
| `r6i.large` | Windows / Shared | 0.092 |
| `r6i.xlarge` | Windows / Shared | 0.184 |
| `r6id.12xlarge` | Windows / Shared | 2.208 |
| `r6id.16xlarge` | Windows / Shared | 2.944 |
| `r6id.24xlarge` | Windows / Shared | 4.416 |
| `r6id.2xlarge` | Windows / Shared | 0.368 |
| `r6id.32xlarge` | Windows / Shared | 5.888 |
| `r6id.4xlarge` | Windows / Shared | 0.736 |
| `r6id.8xlarge` | Windows / Shared | 1.472 |
| `r6id.large` | Windows / Shared | 0.092 |
| `r6id.xlarge` | Windows / Shared | 0.184 |
| `r6idn.12xlarge` | Windows / Shared | 2.208 |
| `r6idn.16xlarge` | Windows / Shared | 2.944 |
| `r6idn.24xlarge` | Windows / Shared | 4.416 |
| `r6idn.2xlarge` | Windows / Shared | 0.368 |
| `r6idn.32xlarge` | Windows / Shared | 5.888 |
| `r6idn.4xlarge` | Windows / Shared | 0.736 |
| `r6idn.8xlarge` | Windows / Shared | 1.472 |
| `r6idn.large` | Windows / Shared | 0.092 |
| `r6idn.xlarge` | Windows / Shared | 0.184 |
| `r6in.12xlarge` | Windows / Shared | 2.208 |
| `r6in.16xlarge` | Windows / Shared | 2.944 |
| `r6in.24xlarge` | Windows / Shared | 4.416 |
| `r6in.2xlarge` | Windows / Shared | 0.368 |
| `r6in.32xlarge` | Windows / Shared | 5.888 |
| `r6in.4xlarge` | Windows / Shared | 0.736 |
| `r6in.8xlarge` | Windows / Shared | 1.472 |
| `r6in.large` | Windows / Shared | 0.092 |
| `r6in.xlarge` | Windows / Shared | 0.184 |
| `r7a.12xlarge` | Windows / Shared | 2.208 |
| `r7a.16xlarge` | Windows / Shared | 2.944 |
| `r7a.24xlarge` | Windows / Shared | 4.416 |
| `r7a.2xlarge` | Windows / Shared | 0.368 |
| `r7a.32xlarge` | Windows / Shared | 5.888 |
| `r7a.48xlarge` | Windows / Shared | 8.832 |
| `r7a.4xlarge` | Windows / Shared | 0.736 |
| `r7a.8xlarge` | Windows / Shared | 1.472 |
| `r7a.large` | Windows / Shared | 0.092 |
| `r7a.medium` | Windows / Shared | 0.046 |
| `r7a.xlarge` | Windows / Shared | 0.184 |
| `r7i.12xlarge` | Windows / Shared | 2.208 |
| `r7i.16xlarge` | Windows / Shared | 2.944 |
| `r7i.24xlarge` | Windows / Shared | 4.416 |
| `r7i.2xlarge` | Windows / Shared | 0.368 |
| `r7i.48xlarge` | Windows / Shared | 8.832 |
| `r7i.4xlarge` | Windows / Shared | 0.736 |
| `r7i.8xlarge` | Windows / Shared | 1.472 |
| `r7i.large` | Windows / Shared | 0.092 |
| `r7i.xlarge` | Windows / Shared | 0.184 |
| `r7iz.12xlarge` | Windows / Shared | 2.208 |
| `r7iz.16xlarge` | Windows / Shared | 2.944 |
| `r7iz.2xlarge` | Windows / Shared | 0.368 |
| `r7iz.32xlarge` | Windows / Shared | 5.888 |
| `r7iz.4xlarge` | Windows / Shared | 0.736 |
| `r7iz.8xlarge` | Windows / Shared | 1.472 |
| `r7iz.large` | Windows / Shared | 0.092 |
| `r7iz.xlarge` | Windows / Shared | 0.184 |
| `r8a.12xlarge` | Windows / Shared | 2.208 |
| `r8a.16xlarge` | Windows / Shared | 2.944 |
| `r8a.24xlarge` | Windows / Shared | 4.416 |
| `r8a.2xlarge` | Windows / Shared | 0.368 |
| `r8a.48xlarge` | Windows / Shared | 8.832 |
| `r8a.4xlarge` | Windows / Shared | 0.736 |
| `r8a.8xlarge` | Windows / Shared | 1.472 |
| `r8a.large` | Windows / Shared | 0.092 |
| `r8a.medium` | Windows / Shared | 0.046 |
| `r8a.xlarge` | Windows / Shared | 0.184 |
| `r8i-flex.12xlarge` | Windows / Shared | 2.0976 |
| `r8i-flex.16xlarge` | Windows / Shared | 2.7968 |
| `r8i-flex.2xlarge` | Windows / Shared | 0.3496 |
| `r8i-flex.4xlarge` | Windows / Shared | 0.6992 |
| `r8i-flex.8xlarge` | Windows / Shared | 1.3984 |
| `r8i-flex.large` | Windows / Shared | 0.0874 |
| `r8i-flex.xlarge` | Windows / Shared | 0.1748 |
| `r8i.12xlarge` | Windows / Shared | 2.208 |
| `r8i.16xlarge` | Windows / Shared | 2.944 |
| `r8i.24xlarge` | Windows / Shared | 4.416 |
| `r8i.2xlarge` | Windows / Shared | 0.368 |
| `r8i.32xlarge` | Windows / Shared | 5.888 |
| `r8i.48xlarge` | Windows / Shared | 8.832 |
| `r8i.4xlarge` | Windows / Shared | 0.736 |
| `r8i.8xlarge` | Windows / Shared | 1.472 |
| `r8i.96xlarge` | Windows / Shared | 17.664 |
| `r8i.large` | Windows / Shared | 0.092 |
| `r8i.xlarge` | Windows / Shared | 0.184 |
| `r8ib.12xlarge` | Windows / Shared | 2.208 |
| `r8ib.16xlarge` | Windows / Shared | 2.944 |
| `r8ib.24xlarge` | Windows / Shared | 4.416 |
| `r8ib.2xlarge` | Windows / Shared | 0.368 |
| `r8ib.32xlarge` | Windows / Shared | 5.888 |
| `r8ib.48xlarge` | Windows / Shared | 8.832 |
| `r8ib.4xlarge` | Windows / Shared | 0.736 |
| `r8ib.8xlarge` | Windows / Shared | 1.472 |
| `r8ib.96xlarge` | Windows / Shared | 17.664 |
| `r8ib.large` | Windows / Shared | 0.092 |
| `r8ib.xlarge` | Windows / Shared | 0.184 |
| `r8id.12xlarge` | Windows / Shared | 2.208 |
| `r8id.16xlarge` | Windows / Shared | 2.944 |
| `r8id.24xlarge` | Windows / Shared | 4.416 |
| `r8id.2xlarge` | Windows / Shared | 0.368 |
| `r8id.32xlarge` | Windows / Shared | 5.888 |
| `r8id.48xlarge` | Windows / Shared | 8.832 |
| `r8id.4xlarge` | Windows / Shared | 0.736 |
| `r8id.8xlarge` | Windows / Shared | 1.472 |
| `r8id.96xlarge` | Windows / Shared | 17.664 |
| `r8id.large` | Windows / Shared | 0.092 |
| `r8id.xlarge` | Windows / Shared | 0.184 |
| `r8idb.12xlarge` | Windows / Shared | 2.208 |
| `r8idb.16xlarge` | Windows / Shared | 2.944 |
| `r8idb.24xlarge` | Windows / Shared | 4.416 |
| `r8idb.2xlarge` | Windows / Shared | 0.368 |
| `r8idb.32xlarge` | Windows / Shared | 5.888 |
| `r8idb.48xlarge` | Windows / Shared | 8.832 |
| `r8idb.4xlarge` | Windows / Shared | 0.736 |
| `r8idb.8xlarge` | Windows / Shared | 1.472 |
| `r8idb.96xlarge` | Windows / Shared | 17.664 |
| `r8idb.large` | Windows / Shared | 0.092 |
| `r8idb.xlarge` | Windows / Shared | 0.184 |
| `r8idn.12xlarge` | Windows / Shared | 2.208 |
| `r8idn.16xlarge` | Windows / Shared | 2.944 |
| `r8idn.24xlarge` | Windows / Shared | 4.416 |
| `r8idn.2xlarge` | Windows / Shared | 0.368 |
| `r8idn.32xlarge` | Windows / Shared | 5.888 |
| `r8idn.48xlarge` | Windows / Shared | 8.832 |
| `r8idn.4xlarge` | Windows / Shared | 0.736 |
| `r8idn.8xlarge` | Windows / Shared | 1.472 |
| `r8idn.96xlarge` | Windows / Shared | 17.664 |
| `r8idn.large` | Windows / Shared | 0.092 |
| `r8idn.xlarge` | Windows / Shared | 0.184 |
| `r8in.12xlarge` | Windows / Shared | 2.208 |
| `r8in.16xlarge` | Windows / Shared | 2.944 |
| `r8in.24xlarge` | Windows / Shared | 4.416 |
| `r8in.2xlarge` | Windows / Shared | 0.368 |
| `r8in.32xlarge` | Windows / Shared | 5.888 |
| `r8in.48xlarge` | Windows / Shared | 8.832 |
| `r8in.4xlarge` | Windows / Shared | 0.736 |
| `r8in.8xlarge` | Windows / Shared | 1.472 |
| `r8in.96xlarge` | Windows / Shared | 17.664 |
| `r8in.large` | Windows / Shared | 0.092 |
| `r8in.xlarge` | Windows / Shared | 0.184 |
| `t2.2xlarge` | Windows / Shared | 0.062 |
| `t2.large` | Windows / Shared | 0.028 |
| `t2.medium` | Windows / Shared | 0.018 |
| `t2.micro` | Windows / Shared | 0.0046 |
| `t2.nano` | Windows / Shared | 0.0023 |
| `t2.small` | Windows / Shared | 0.0092 |
| `t2.xlarge` | Windows / Shared | 0.041 |
| `t3.2xlarge` | Windows / Shared | 0.1472 |
| `t3.large` | Windows / Shared | 0.0276 |
| `t3.medium` | Windows / Shared | 0.0184 |
| `t3.micro` | Windows / Shared | 0.0092 |
| `t3.nano` | Windows / Shared | 0.0046 |
| `t3.small` | Windows / Shared | 0.0184 |
| `t3.xlarge` | Windows / Shared | 0.0736 |
| `t3a.2xlarge` | Windows / Shared | 0.1472 |
| `t3a.large` | Windows / Shared | 0.0276 |
| `t3a.medium` | Windows / Shared | 0.0184 |
| `t3a.micro` | Windows / Shared | 0.0092 |
| `t3a.nano` | Windows / Shared | 0.0046 |
| `t3a.small` | Windows / Shared | 0.0184 |
| `t3a.xlarge` | Windows / Shared | 0.0736 |
| `t8i.medium` | Windows / Shared | 0.02208 |
| `t8i.micro` | Windows / Shared | 0.01104 |
| `t8i.nano` | Windows / Shared | 0.00552 |
| `t8i.small` | Windows / Shared | 0.02208 |
| `u-12tb1.112xlarge` | Windows / Shared | 20.608 |
| `u-18tb1.112xlarge` | Windows / Shared | 20.608 |
| `u-24tb1.112xlarge` | Windows / Shared | 20.608 |
| `u-3tb1.56xlarge` | Windows / Shared | 10.304 |
| `u-6tb1.112xlarge` | Windows / Shared | 20.608 |
| `u-6tb1.56xlarge` | Windows / Shared | 10.304 |
| `u-9tb1.112xlarge` | Windows / Shared | 20.608 |
| `u7i-12tb.224xlarge` | Windows / Shared | 41.216 |
| `u7i-6tb.112xlarge` | Windows / Shared | 20.608 |
| `u7i-8tb.112xlarge` | Windows / Shared | 20.608 |
| `u7in-16tb.224xlarge` | Windows / Shared | 41.216 |
| `u7in-24tb.224xlarge` | Windows / Shared | 41.216 |
| `u7in-32tb.224xlarge` | Windows / Shared | 41.216 |
| `x1.16xlarge` | Windows / Shared | 2.944 |
| `x1.32xlarge` | Windows / Shared | 5.888 |
| `x1e.16xlarge` | Windows / Shared | 2.944 |
| `x1e.2xlarge` | Windows / Shared | 0.368 |
| `x1e.32xlarge` | Windows / Shared | 5.888 |
| `x1e.4xlarge` | Windows / Shared | 0.736 |
| `x1e.8xlarge` | Windows / Shared | 1.472 |
| `x1e.xlarge` | Windows / Shared | 0.184 |
| `x2idn.16xlarge` | Windows / Shared | 2.944 |
| `x2idn.24xlarge` | Windows / Shared | 4.416 |
| `x2idn.32xlarge` | Windows / Shared | 5.888 |
| `x2iedn.16xlarge` | Windows / Shared | 2.944 |
| `x2iedn.24xlarge` | Windows / Shared | 4.416 |
| `x2iedn.2xlarge` | Windows / Shared | 0.368 |
| `x2iedn.32xlarge` | Windows / Shared | 5.888 |
| `x2iedn.4xlarge` | Windows / Shared | 0.736 |
| `x2iedn.8xlarge` | Windows / Shared | 1.472 |
| `x2iedn.xlarge` | Windows / Shared | 0.184 |
| `x2iezn.12xlarge` | Windows / Shared | 2.208 |
| `x2iezn.2xlarge` | Windows / Shared | 0.368 |
| `x2iezn.4xlarge` | Windows / Shared | 0.736 |
| `x2iezn.6xlarge` | Windows / Shared | 1.104 |
| `x2iezn.8xlarge` | Windows / Shared | 1.472 |
| `x8aedz.12xlarge` | Windows / Shared | 2.208 |
| `x8aedz.24xlarge` | Windows / Shared | 4.416 |
| `x8aedz.3xlarge` | Windows / Shared | 0.552 |
| `x8aedz.6xlarge` | Windows / Shared | 1.104 |
| `x8aedz.large` | Windows / Shared | 0.092 |
| `x8aedz.xlarge` | Windows / Shared | 0.184 |
| `x8i.12xlarge` | Windows / Shared | 2.208 |
| `x8i.16xlarge` | Windows / Shared | 2.944 |
| `x8i.24xlarge` | Windows / Shared | 4.416 |
| `x8i.2xlarge` | Windows / Shared | 0.368 |
| `x8i.32xlarge` | Windows / Shared | 5.888 |
| `x8i.48xlarge` | Windows / Shared | 8.832 |
| `x8i.4xlarge` | Windows / Shared | 0.736 |
| `x8i.64xlarge` | Windows / Shared | 11.776 |
| `x8i.8xlarge` | Windows / Shared | 1.472 |
| `x8i.96xlarge` | Windows / Shared | 17.664 |
| `x8i.large` | Windows / Shared | 0.092 |
| `x8i.xlarge` | Windows / Shared | 0.184 |
| `z1d.12xlarge` | Windows / Shared | 2.208 |
| `z1d.2xlarge` | Windows / Shared | 0.368 |
| `z1d.3xlarge` | Windows / Shared | 0.552 |
| `z1d.6xlarge` | Windows / Shared | 1.104 |
| `z1d.large` | Windows / Shared | 0.092 |
| `z1d.xlarge` | Windows / Shared | 0.184 |

## Data transfer

Traffic between Availability Zones of one region costs **0.01** USD per GB in each direction, in every region. Traffic between regions is charged once, to the sending region, at the rate below; the receiving region's usage is free. A destination that is not listed as different costs the source region's usual rate.

| From region | USD per GB sent | Destinations that differ |
|---|---|---|
| `af-south-1` | 0.147 | — |
| `ap-east-1` | 0.09 | — |
| `ap-east-2` | 0.08 | 0.09: `ap-northeast-3`; 0.11: `af-south-1`, `il-central-1`, `me-central-1`, `me-south-1`; 0.14: `mx-central-1`, `sa-east-1` |
| `ap-northeast-1` | 0.09 | — |
| `ap-northeast-2` | 0.08 | — |
| `ap-northeast-3` | 0.09 | 0.08: `ap-east-2` |
| `ap-south-1` | 0.086 | — |
| `ap-south-2` | 0.086 | — |
| `ap-southeast-1` | 0.09 | 0.08: `ap-southeast-5`, `ap-southeast-7` |
| `ap-southeast-2` | 0.098 | 0.08: `ap-southeast-4`, `ap-southeast-6` |
| `ap-southeast-3` | 0.1 | no AWS rate: `ap-northeast-3`, `sa-east-1` |
| `ap-southeast-4` | 0.1 | 0.08: `ap-southeast-2`, `ap-southeast-6`; 0.14: `il-central-1`, `me-central-1`, `me-south-1` |
| `ap-southeast-5` | 0.08 | 0.11: `af-south-1`, `il-central-1`, `me-central-1`, `me-south-1`; 0.14: `sa-east-1` |
| `ap-southeast-6` | 0.098 | 0.08: `ap-southeast-2`, `ap-southeast-4` |
| `ap-southeast-7` | 0.08 | 0.11: `af-south-1`, `il-central-1`, `me-central-1`, `me-south-1`; 0.14: `sa-east-1` |
| `ca-central-1` | 0.02 | 0.08: `ap-southeast-7` |
| `ca-west-1` | 0.08 | 0.02: `ca-central-1`, `mx-central-1`, `us-east-1`, `us-east-2`, `us-gov-east-1`, `us-gov-west-1`, `us-west-1`, `us-west-2`; 0.05: `eu-central-1`, `eu-central-2`, `eu-north-1`, `eu-south-1`, `eu-south-2`, `eu-west-1`, `eu-west-2`, `eu-west-3`, `sa-east-1`; 0.14: `af-south-1`, `il-central-1`, `me-central-1`, `me-south-1` |
| `eu-central-1` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-central-2` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-north-1` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-south-1` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-south-2` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-west-1` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-west-2` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `eu-west-3` | 0.02 | 0.05: `ca-west-1`, `mx-central-1`; 0.08: `ap-southeast-7` |
| `il-central-1` | 0.08 | 0.15: `ap-southeast-2`, `ap-southeast-4`, `ap-southeast-6` |
| `me-central-1` | 0.085 | 0.1105: `ap-southeast-7` |
| `me-south-1` | 0.1105 | — |
| `mx-central-1` | 0.08 | 0.02: `ca-central-1`, `ca-west-1`, `us-east-1`, `us-east-2`, `us-gov-east-1`, `us-gov-west-1`, `us-west-1`, `us-west-2`; 0.05: `eu-central-1`, `eu-central-2`, `eu-north-1`, `eu-south-1`, `eu-south-2`, `eu-west-1`, `eu-west-2`, `eu-west-3`, `sa-east-1`; 0.14: `af-south-1`, `il-central-1`, `me-central-1`, `me-south-1` |
| `sa-east-1` | 0.138 | 0.14: `ap-southeast-7` |
| `us-east-1` | 0.02 | 0.01: `us-east-2`; 0.08: `ap-southeast-7` |
| `us-east-2` | 0.02 | 0.01: `us-east-1`; 0.08: `ap-southeast-7` |
| `us-gov-east-1` | 0.03 | 0.08: `ap-southeast-7` |
| `us-gov-west-1` | 0.03 | 0.08: `ap-southeast-7` |
| `us-west-1` | 0.02 | 0.08: `ap-southeast-7` |
| `us-west-2` | 0.02 | 0.08: `ap-southeast-7` |

## Global (region-independent) values

These values are identical in every region, so they are stored once in the top-level `global` block instead of being repeated in each region block. The EKS extended-support surcharge and the vCPU count of every RDS DB instance class live here; a value that varies by region stays under `services.<service>.<region>`.

| Field | Value |
|---|---|
| `global.cloudwatch.dashboard_per_month` | 3 |
| `global.eks.cluster.extended_support_hourly_price` | 0.5 |
| `global.rds.instance_vcpus.db.m1.large` | 2 |
| `global.rds.instance_vcpus.db.m1.medium` | 1 |
| `global.rds.instance_vcpus.db.m1.small` | 1 |
| `global.rds.instance_vcpus.db.m1.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m2.2xlarge` | 4 |
| `global.rds.instance_vcpus.db.m2.4xlarge` | 8 |
| `global.rds.instance_vcpus.db.m2.xlarge` | 2 |
| `global.rds.instance_vcpus.db.m3.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m3.large` | 2 |
| `global.rds.instance_vcpus.db.m3.medium` | 1 |
| `global.rds.instance_vcpus.db.m3.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m4.10xlarge` | 40 |
| `global.rds.instance_vcpus.db.m4.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m4.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m4.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m4.large` | 2 |
| `global.rds.instance_vcpus.db.m4.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m5.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m5.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m5.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m5.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m5.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m5.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m5.large` | 2 |
| `global.rds.instance_vcpus.db.m5.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m5d.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m5d.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m5d.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m5d.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m5d.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m5d.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m5d.large` | 2 |
| `global.rds.instance_vcpus.db.m5d.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6g.large` | 2 |
| `global.rds.instance_vcpus.db.m6g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6gd.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6gd.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6gd.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6gd.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6gd.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6gd.large` | 2 |
| `global.rds.instance_vcpus.db.m6gd.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m6i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6i.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.m6i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6i.large` | 2 |
| `global.rds.instance_vcpus.db.m6i.metal` | 128 |
| `global.rds.instance_vcpus.db.m6i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6id.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6id.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6id.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m6id.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6id.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.m6id.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6id.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6id.large` | 2 |
| `global.rds.instance_vcpus.db.m6id.metal` | 128 |
| `global.rds.instance_vcpus.db.m6id.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6idn.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6idn.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6idn.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m6idn.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6idn.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.m6idn.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6idn.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6idn.large` | 2 |
| `global.rds.instance_vcpus.db.m6idn.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m6in.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m6in.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m6in.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m6in.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m6in.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.m6in.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m6in.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m6in.large` | 2 |
| `global.rds.instance_vcpus.db.m6in.metal` | 128 |
| `global.rds.instance_vcpus.db.m6in.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m7g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m7g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m7g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m7g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m7g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m7g.large` | 2 |
| `global.rds.instance_vcpus.db.m7g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m7i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m7i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m7i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m7i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m7i.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m7i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m7i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m7i.large` | 2 |
| `global.rds.instance_vcpus.db.m7i.metal-24xl` | 96 |
| `global.rds.instance_vcpus.db.m7i.metal-48xl` | 192 |
| `global.rds.instance_vcpus.db.m7i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m8a.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m8a.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m8a.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m8a.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m8a.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m8a.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m8a.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m8a.large` | 2 |
| `global.rds.instance_vcpus.db.m8a.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m8g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m8g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m8g.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m8g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m8g.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m8g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m8g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m8g.large` | 2 |
| `global.rds.instance_vcpus.db.m8g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m8gd.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m8gd.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m8gd.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m8gd.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m8gd.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m8gd.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m8gd.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m8gd.large` | 2 |
| `global.rds.instance_vcpus.db.m8gd.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m8i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m8i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m8i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m8i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m8i.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.m8i.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m8i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m8i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m8i.large` | 2 |
| `global.rds.instance_vcpus.db.m8i.metal-48xl` | 192 |
| `global.rds.instance_vcpus.db.m8i.metal-96xl` | 384 |
| `global.rds.instance_vcpus.db.m8i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.m9g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.m9g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.m9g.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.m9g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.m9g.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.m9g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.m9g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.m9g.large` | 2 |
| `global.rds.instance_vcpus.db.m9g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r3.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r3.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r3.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r3.large` | 2 |
| `global.rds.instance_vcpus.db.r3.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r4.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r4.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r4.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r4.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r4.large` | 2 |
| `global.rds.instance_vcpus.db.r4.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r5.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r5.12xlarge.tpc2.mem2x` | 48 |
| `global.rds.instance_vcpus.db.r5.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r5.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r5.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r5.2xlarge.tpc1.mem2x` | 8 |
| `global.rds.instance_vcpus.db.r5.2xlarge.tpc2.mem4x` | 8 |
| `global.rds.instance_vcpus.db.r5.2xlarge.tpc2.mem8x` | 8 |
| `global.rds.instance_vcpus.db.r5.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r5.4xlarge.tpc2.mem2x` | 16 |
| `global.rds.instance_vcpus.db.r5.4xlarge.tpc2.mem3x` | 16 |
| `global.rds.instance_vcpus.db.r5.4xlarge.tpc2.mem4x` | 16 |
| `global.rds.instance_vcpus.db.r5.6xlarge.tpc2.mem4x` | 24 |
| `global.rds.instance_vcpus.db.r5.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r5.8xlarge.tpc2.mem3x` | 32 |
| `global.rds.instance_vcpus.db.r5.large` | 2 |
| `global.rds.instance_vcpus.db.r5.large.tpc1.mem2x` | 2 |
| `global.rds.instance_vcpus.db.r5.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r5.xlarge.tpc2.mem2x` | 4 |
| `global.rds.instance_vcpus.db.r5.xlarge.tpc2.mem4x` | 4 |
| `global.rds.instance_vcpus.db.r5b.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r5b.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r5b.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r5b.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r5b.2xlarge.tpc1.mem2x` | 8 |
| `global.rds.instance_vcpus.db.r5b.2xlarge.tpc2.mem4x` | 8 |
| `global.rds.instance_vcpus.db.r5b.2xlarge.tpc2.mem8x` | 8 |
| `global.rds.instance_vcpus.db.r5b.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r5b.4xlarge.tpc2.mem2x` | 16 |
| `global.rds.instance_vcpus.db.r5b.4xlarge.tpc2.mem3x` | 16 |
| `global.rds.instance_vcpus.db.r5b.4xlarge.tpc2.mem4x` | 16 |
| `global.rds.instance_vcpus.db.r5b.6xlarge.tpc2.mem4x` | 24 |
| `global.rds.instance_vcpus.db.r5b.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r5b.8xlarge.tpc2.mem3x` | 32 |
| `global.rds.instance_vcpus.db.r5b.large` | 2 |
| `global.rds.instance_vcpus.db.r5b.large.tpc1.mem2x` | 2 |
| `global.rds.instance_vcpus.db.r5b.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r5b.xlarge.tpc2.mem2x` | 4 |
| `global.rds.instance_vcpus.db.r5b.xlarge.tpc2.mem4x` | 4 |
| `global.rds.instance_vcpus.db.r5d.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r5d.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r5d.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r5d.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r5d.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r5d.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r5d.large` | 2 |
| `global.rds.instance_vcpus.db.r5d.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6g.large` | 2 |
| `global.rds.instance_vcpus.db.r6g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6gd.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6gd.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6gd.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6gd.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6gd.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6gd.large` | 2 |
| `global.rds.instance_vcpus.db.r6gd.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6i.12xlarge.tpc2.mem2x` | 48 |
| `global.rds.instance_vcpus.db.r6i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r6i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6i.2xlarge.tpc1.mem2x` | 8 |
| `global.rds.instance_vcpus.db.r6i.2xlarge.tpc2.mem4x` | 8 |
| `global.rds.instance_vcpus.db.r6i.2xlarge.tpc2.mem8x` | 8 |
| `global.rds.instance_vcpus.db.r6i.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.r6i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6i.4xlarge.tpc2.mem2x` | 16 |
| `global.rds.instance_vcpus.db.r6i.4xlarge.tpc2.mem3x` | 16 |
| `global.rds.instance_vcpus.db.r6i.4xlarge.tpc2.mem4x` | 16 |
| `global.rds.instance_vcpus.db.r6i.4xlarge.tpc2.mem8x` | 16 |
| `global.rds.instance_vcpus.db.r6i.6xlarge.tpc2.mem4x` | 24 |
| `global.rds.instance_vcpus.db.r6i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6i.8xlarge.tpc2.mem3x` | 32 |
| `global.rds.instance_vcpus.db.r6i.8xlarge.tpc2.mem4x` | 32 |
| `global.rds.instance_vcpus.db.r6i.large` | 2 |
| `global.rds.instance_vcpus.db.r6i.large.tpc1.mem2x` | 2 |
| `global.rds.instance_vcpus.db.r6i.metal` | 128 |
| `global.rds.instance_vcpus.db.r6i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6i.xlarge.tpc2.mem2x` | 4 |
| `global.rds.instance_vcpus.db.r6i.xlarge.tpc2.mem4x` | 4 |
| `global.rds.instance_vcpus.db.r6id.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6id.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6id.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r6id.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6id.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.r6id.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6id.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6id.large` | 2 |
| `global.rds.instance_vcpus.db.r6id.metal` | 128 |
| `global.rds.instance_vcpus.db.r6id.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6idn.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6idn.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6idn.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r6idn.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6idn.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.r6idn.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6idn.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6idn.large` | 2 |
| `global.rds.instance_vcpus.db.r6idn.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r6in.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r6in.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r6in.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r6in.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r6in.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.r6in.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r6in.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r6in.large` | 2 |
| `global.rds.instance_vcpus.db.r6in.metal` | 128 |
| `global.rds.instance_vcpus.db.r6in.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r7g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r7g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r7g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r7g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r7g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r7g.large` | 2 |
| `global.rds.instance_vcpus.db.r7g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r7i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r7i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r7i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r7i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r7i.2xlarge.tpc2.mem4x` | 8 |
| `global.rds.instance_vcpus.db.r7i.2xlarge.tpc2.mem8x` | 8 |
| `global.rds.instance_vcpus.db.r7i.3xlarge.tpc2.mem4x` | 12 |
| `global.rds.instance_vcpus.db.r7i.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r7i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r7i.4xlarge.tpc2.mem2x` | 16 |
| `global.rds.instance_vcpus.db.r7i.4xlarge.tpc2.mem3x` | 16 |
| `global.rds.instance_vcpus.db.r7i.4xlarge.tpc2.mem4x` | 16 |
| `global.rds.instance_vcpus.db.r7i.6xlarge.tpc2.mem2x` | 24 |
| `global.rds.instance_vcpus.db.r7i.6xlarge.tpc2.mem4x` | 24 |
| `global.rds.instance_vcpus.db.r7i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r7i.8xlarge.tpc2.mem2x` | 32 |
| `global.rds.instance_vcpus.db.r7i.8xlarge.tpc2.mem3x` | 32 |
| `global.rds.instance_vcpus.db.r7i.large` | 2 |
| `global.rds.instance_vcpus.db.r7i.metal-24xl` | 96 |
| `global.rds.instance_vcpus.db.r7i.metal-48xl` | 192 |
| `global.rds.instance_vcpus.db.r7i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r7i.xlarge.tpc2.mem2x` | 4 |
| `global.rds.instance_vcpus.db.r7i.xlarge.tpc2.mem4x` | 4 |
| `global.rds.instance_vcpus.db.r8a.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r8a.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r8a.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r8a.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r8a.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r8a.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r8a.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r8a.large` | 2 |
| `global.rds.instance_vcpus.db.r8a.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r8g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r8g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r8g.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r8g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r8g.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r8g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r8g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r8g.large` | 2 |
| `global.rds.instance_vcpus.db.r8g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r8gd.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r8gd.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r8gd.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r8gd.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r8gd.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r8gd.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r8gd.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r8gd.large` | 2 |
| `global.rds.instance_vcpus.db.r8gd.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r8i.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r8i.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r8i.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r8i.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r8i.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.r8i.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r8i.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r8i.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r8i.large` | 2 |
| `global.rds.instance_vcpus.db.r8i.metal-48xl` | 192 |
| `global.rds.instance_vcpus.db.r8i.metal-96xl` | 384 |
| `global.rds.instance_vcpus.db.r8i.xlarge` | 4 |
| `global.rds.instance_vcpus.db.r9g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.r9g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.r9g.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.r9g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.r9g.48xlarge` | 192 |
| `global.rds.instance_vcpus.db.r9g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.r9g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.r9g.large` | 2 |
| `global.rds.instance_vcpus.db.r9g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.t1.micro` | 1 |
| `global.rds.instance_vcpus.db.t2.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.t2.large` | 2 |
| `global.rds.instance_vcpus.db.t2.medium` | 2 |
| `global.rds.instance_vcpus.db.t2.micro` | 1 |
| `global.rds.instance_vcpus.db.t2.small` | 1 |
| `global.rds.instance_vcpus.db.t2.xlarge` | 4 |
| `global.rds.instance_vcpus.db.t3.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.t3.large` | 2 |
| `global.rds.instance_vcpus.db.t3.medium` | 2 |
| `global.rds.instance_vcpus.db.t3.micro` | 2 |
| `global.rds.instance_vcpus.db.t3.small` | 2 |
| `global.rds.instance_vcpus.db.t3.xlarge` | 4 |
| `global.rds.instance_vcpus.db.t4g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.t4g.large` | 2 |
| `global.rds.instance_vcpus.db.t4g.medium` | 2 |
| `global.rds.instance_vcpus.db.t4g.micro` | 2 |
| `global.rds.instance_vcpus.db.t4g.small` | 2 |
| `global.rds.instance_vcpus.db.t4g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.x1.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.x1.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.x1e.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.x1e.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.x1e.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.x1e.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.x1e.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.x1e.xlarge` | 4 |
| `global.rds.instance_vcpus.db.x2g.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.x2g.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.x2g.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.x2g.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.x2g.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.x2g.large` | 2 |
| `global.rds.instance_vcpus.db.x2g.xlarge` | 4 |
| `global.rds.instance_vcpus.db.x2idn.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.x2idn.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.x2idn.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.x2idn.metal` | 128 |
| `global.rds.instance_vcpus.db.x2iedn.16xlarge` | 64 |
| `global.rds.instance_vcpus.db.x2iedn.24xlarge` | 96 |
| `global.rds.instance_vcpus.db.x2iedn.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.x2iedn.32xlarge` | 128 |
| `global.rds.instance_vcpus.db.x2iedn.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.x2iedn.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.x2iedn.metal` | 128 |
| `global.rds.instance_vcpus.db.x2iedn.xlarge` | 4 |
| `global.rds.instance_vcpus.db.x2iezn.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.x2iezn.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.x2iezn.4xlarge` | 16 |
| `global.rds.instance_vcpus.db.x2iezn.6xlarge` | 24 |
| `global.rds.instance_vcpus.db.x2iezn.8xlarge` | 32 |
| `global.rds.instance_vcpus.db.x2iezn.metal` | 48 |
| `global.rds.instance_vcpus.db.z1d.12xlarge` | 48 |
| `global.rds.instance_vcpus.db.z1d.2xlarge` | 8 |
| `global.rds.instance_vcpus.db.z1d.3xlarge` | 12 |
| `global.rds.instance_vcpus.db.z1d.6xlarge` | 24 |
| `global.rds.instance_vcpus.db.z1d.large` | 2 |
| `global.rds.instance_vcpus.db.z1d.xlarge` | 4 |

## Services

Each service section shows its **`us-east-1`** block. Every other exported region carries the same schema keys, with regional values; `pricing/aws_pricing.json` is authoritative for all 36 regions.

### `apigateway`

36 regions; 9 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `HTTP.requests_per_million` | 1 |
| `HTTP.requests_per_million_above.300000000` | 0.9 |
| `REST.requests_per_million` | 3.5 |
| `REST.requests_per_million_above.1000000000` | 2.38 |
| `REST.requests_per_million_above.20000000000` | 1.51 |
| `REST.requests_per_million_above.333000000` | 2.8 |
| `WEBSOCKET.connection_minutes_per_million` | 0.25 |
| `WEBSOCKET.messages_per_million` | 1 |
| `WEBSOCKET.messages_per_million_above.1000000000` | 0.8 |

### `athena`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `capacity_per_dpu_hour` | 0.3 |
| `data_scanned_per_tb` | 5 |

### `bedrock`

36 regions; 246 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.batch.input_per_million` | 0.11 |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.batch.input_usagetype` | USE1-qwen.qwen3-235b-a22b-2507-mantle-input-tokens-batch |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.batch.output_per_million` | 0.44 |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.batch.output_usagetype` | USE1-qwen.qwen3-235b-a22b-2507-mantle-output-tokens-batch |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.standard.input_per_million` | 0.22 |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.standard.input_usagetype` | USE1-qwen.qwen3-235b-a22b-2507-mantle-input-tokens-standard |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.standard.output_per_million` | 0.88 |
| `models.Alibaba (Qwen).Qwen3 235B A22B 2507.standard.output_usagetype` | USE1-qwen.qwen3-235b-a22b-2507-mantle-output-tokens-standard |
| `models.Amazon.Amazon Ergo 1.0.batch.cache_read_per_million` | 0.033 |
| `models.Amazon.Amazon Ergo 1.0.batch.cache_read_usagetype` | USE1-amazon.ergo-1.0-mantle-cache-read-tokens-batch |
| `models.Amazon.Amazon Ergo 1.0.batch.input_per_million` | 1.1 |
| `models.Amazon.Amazon Ergo 1.0.batch.input_usagetype` | USE1-amazon.ergo-1.0-mantle-input-tokens-batch |
| `models.Amazon.Amazon Ergo 1.0.batch.output_per_million` | 3.3 |
| `models.Amazon.Amazon Ergo 1.0.batch.output_usagetype` | USE1-amazon.ergo-1.0-mantle-output-tokens-batch |
| `models.Amazon.Amazon Ergo 1.0.global_batch.cache_read_per_million` | 0.03 |
| `models.Amazon.Amazon Ergo 1.0.global_batch.cache_read_usagetype` | USE1-amazon.ergo-1.0-mantle-cache-read-tokens-global-batch |
| `models.Amazon.Amazon Ergo 1.0.global_batch.input_per_million` | 1 |
| `models.Amazon.Amazon Ergo 1.0.global_batch.input_usagetype` | USE1-amazon.ergo-1.0-mantle-input-tokens-global-batch |
| `models.Amazon.Amazon Ergo 1.0.global_batch.output_per_million` | 3 |
| `models.Amazon.Amazon Ergo 1.0.global_batch.output_usagetype` | USE1-amazon.ergo-1.0-mantle-output-tokens-global-batch |
| `models.Amazon.Amazon Ergo 1.0.global_standard.cache_read_per_million` | 0.03 |
| `models.Amazon.Amazon Ergo 1.0.global_standard.cache_read_usagetype` | USE1-amazon.ergo-1.0-mantle-cache-read-tokens-global-standard |
| `models.Amazon.Amazon Ergo 1.0.global_standard.input_per_million` | 1 |
| `models.Amazon.Amazon Ergo 1.0.global_standard.input_usagetype` | USE1-amazon.ergo-1.0-mantle-input-tokens-global-standard |
| `models.Amazon.Amazon Ergo 1.0.global_standard.output_per_million` | 3 |
| `models.Amazon.Amazon Ergo 1.0.global_standard.output_usagetype` | USE1-amazon.ergo-1.0-mantle-output-tokens-global-standard |
| `models.Amazon.Amazon Ergo 1.0.standard.cache_read_per_million` | 0.033 |
| `models.Amazon.Amazon Ergo 1.0.standard.cache_read_usagetype` | USE1-amazon.ergo-1.0-mantle-cache-read-tokens-standard |
| `models.Amazon.Amazon Ergo 1.0.standard.input_per_million` | 1.1 |
| `models.Amazon.Amazon Ergo 1.0.standard.input_usagetype` | USE1-amazon.ergo-1.0-mantle-input-tokens-standard |
| `models.Amazon.Amazon Ergo 1.0.standard.output_per_million` | 3.3 |
| `models.Amazon.Amazon Ergo 1.0.standard.output_usagetype` | USE1-amazon.ergo-1.0-mantle-output-tokens-standard |
| `models.Amazon.Nova 2.0 Lite.batch.input_per_million` | 0.165 |
| `models.Amazon.Nova 2.0 Lite.batch.input_usagetype` | USE1-Nova2.0Lite-input-tokens-batch |
| `models.Amazon.Nova 2.0 Lite.batch.output_per_million` | 1.375 |
| `models.Amazon.Nova 2.0 Lite.batch.output_usagetype` | USE1-Nova2.0Lite-output-tokens-batch |
| `models.Amazon.Nova 2.0 Lite.global_batch.input_per_million` | 0.15 |
| `models.Amazon.Nova 2.0 Lite.global_batch.input_usagetype` | USE1-Nova2.0Lite-input-tokens-cross-region-global-batch |
| `models.Amazon.Nova 2.0 Lite.global_batch.output_per_million` | 1.25 |
| `models.Amazon.Nova 2.0 Lite.global_batch.output_usagetype` | USE1-Nova2.0Lite-output-tokens-cross-region-global-batch |
| `models.Amazon.Nova 2.0 Lite.global_standard.cache_read_per_million` | 0.075 |
| `models.Amazon.Nova 2.0 Lite.global_standard.cache_read_usagetype` | USE1-Nova2.0Lite-cache-read-input-token-count-cross-region-global |
| `models.Amazon.Nova 2.0 Lite.global_standard.input_per_million` | 0.3 |
| `models.Amazon.Nova 2.0 Lite.global_standard.input_usagetype` | USE1-Nova2.0Lite-input-tokens-cross-region-global |
| `models.Amazon.Nova 2.0 Lite.global_standard.output_per_million` | 2.5 |
| `models.Amazon.Nova 2.0 Lite.global_standard.output_usagetype` | USE1-Nova2.0Lite-output-tokens-cross-region-global |
| `models.Amazon.Nova 2.0 Lite.standard.cache_read_per_million` | 0.0825 |
| `models.Amazon.Nova 2.0 Lite.standard.cache_read_usagetype` | USE1-Nova2.0Lite-cache-read-input-token-count |
| `models.Amazon.Nova 2.0 Lite.standard.input_per_million` | 0.33 |
| `models.Amazon.Nova 2.0 Lite.standard.input_usagetype` | USE1-Nova2.0Lite-input-tokens |
| `models.Amazon.Nova 2.0 Lite.standard.output_per_million` | 2.75 |
| `models.Amazon.Nova 2.0 Lite.standard.output_usagetype` | USE1-Nova2.0Lite-output-tokens |
| `models.Amazon.Nova 2.0 Pro.batch.input_per_million` | 0.6875 |
| `models.Amazon.Nova 2.0 Pro.batch.input_usagetype` | USE1-Nova2.0Pro-text-input-tokens-batch |
| `models.Amazon.Nova 2.0 Pro.batch.output_per_million` | 5.5 |
| `models.Amazon.Nova 2.0 Pro.batch.output_usagetype` | USE1-Nova2.0Pro-text-output-tokens-batch |
| `models.Amazon.Nova 2.0 Pro.global_batch.input_per_million` | 0.625 |
| `models.Amazon.Nova 2.0 Pro.global_batch.input_usagetype` | USE1-Nova2.0Pro-text-input-tokens-cross-region-global-batch |
| `models.Amazon.Nova 2.0 Pro.global_batch.output_per_million` | 5 |
| `models.Amazon.Nova 2.0 Pro.global_batch.output_usagetype` | USE1-Nova2.0Pro-text-output-tokens-cross-region-global-batch |
| `models.Amazon.Nova 2.0 Pro.global_standard.input_per_million` | 1.25 |
| `models.Amazon.Nova 2.0 Pro.global_standard.input_usagetype` | USE1-Nova2.0Pro-text-input-tokens-cross-region-global |
| `models.Amazon.Nova 2.0 Pro.global_standard.output_per_million` | 10 |
| `models.Amazon.Nova 2.0 Pro.global_standard.output_usagetype` | USE1-Nova2.0Pro-text-output-tokens-cross-region-global |
| `models.Amazon.Nova 2.0 Pro.standard.input_per_million` | 1.375 |
| `models.Amazon.Nova 2.0 Pro.standard.input_usagetype` | USE1-Nova2.0Pro-text-input-tokens |
| `models.Amazon.Nova 2.0 Pro.standard.output_per_million` | 11 |
| `models.Amazon.Nova 2.0 Pro.standard.output_usagetype` | USE1-Nova2.0Pro-text-output-tokens |
| `models.Amazon.Nova Micro.batch.input_per_million` | 0.0175 |
| `models.Amazon.Nova Micro.batch.input_usagetype` | USE1-NovaMicro-input-tokens-batch |
| `models.Amazon.Nova Micro.batch.output_per_million` | 0.07 |
| `models.Amazon.Nova Micro.batch.output_usagetype` | USE1-NovaMicro-output-tokens-batch |
| `models.Amazon.Nova Micro.standard.cache_read_per_million` | 0.00875 |
| `models.Amazon.Nova Micro.standard.cache_read_usagetype` | USE1-NovaMicro-cache-read-input-token-count |
| `models.Amazon.Nova Micro.standard.input_per_million` | 0.035 |
| `models.Amazon.Nova Micro.standard.input_usagetype` | USE1-NovaMicro-input-tokens |
| `models.Amazon.Nova Micro.standard.output_per_million` | 0.14 |
| `models.Amazon.Nova Micro.standard.output_usagetype` | USE1-NovaMicro-output-tokens |
| `models.Anthropic.Claude Haiku 5.5.global_standard.cache_read_per_million` | 0.01 |
| `models.Anthropic.Claude Haiku 5.5.global_standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_global_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.global_standard.cache_write_per_million` | 0.125 |
| `models.Anthropic.Claude Haiku 5.5.global_standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_global_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.global_standard.input_per_million` | 0.1 |
| `models.Anthropic.Claude Haiku 5.5.global_standard.input_usagetype` | USE1-MP:USE1_input_tokens_global_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.global_standard.output_per_million` | 0.5 |
| `models.Anthropic.Claude Haiku 5.5.global_standard.output_usagetype` | USE1-MP:USE1_output_tokens_global_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.standard.cache_read_per_million` | 0.011 |
| `models.Anthropic.Claude Haiku 5.5.standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.standard.cache_write_per_million` | 0.1375 |
| `models.Anthropic.Claude Haiku 5.5.standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.standard.input_per_million` | 0.11 |
| `models.Anthropic.Claude Haiku 5.5.standard.input_usagetype` | USE1-MP:USE1_input_tokens_standard-Units |
| `models.Anthropic.Claude Haiku 5.5.standard.output_per_million` | 0.55 |
| `models.Anthropic.Claude Haiku 5.5.standard.output_usagetype` | USE1-MP:USE1_output_tokens_standard-Units |
| `models.Anthropic.Claude Opus 5.5.global_standard.cache_read_per_million` | 0.2 |
| `models.Anthropic.Claude Opus 5.5.global_standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_global_standard-Units |
| `models.Anthropic.Claude Opus 5.5.global_standard.cache_write_per_million` | 5 |
| `models.Anthropic.Claude Opus 5.5.global_standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_global_standard-Units |
| `models.Anthropic.Claude Opus 5.5.global_standard.input_per_million` | 4 |
| `models.Anthropic.Claude Opus 5.5.global_standard.input_usagetype` | USE1-MP:USE1_input_tokens_global_standard-Units |
| `models.Anthropic.Claude Opus 5.5.global_standard.output_per_million` | 20 |
| `models.Anthropic.Claude Opus 5.5.global_standard.output_usagetype` | USE1-MP:USE1_output_tokens_global_standard-Units |
| `models.Anthropic.Claude Opus 5.5.standard.cache_read_per_million` | 0.22 |
| `models.Anthropic.Claude Opus 5.5.standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_standard-Units |
| `models.Anthropic.Claude Opus 5.5.standard.cache_write_per_million` | 5.5 |
| `models.Anthropic.Claude Opus 5.5.standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_standard-Units |
| `models.Anthropic.Claude Opus 5.5.standard.input_per_million` | 4.4 |
| `models.Anthropic.Claude Opus 5.5.standard.input_usagetype` | USE1-MP:USE1_input_tokens_standard-Units |
| `models.Anthropic.Claude Opus 5.5.standard.output_per_million` | 22 |
| `models.Anthropic.Claude Opus 5.5.standard.output_usagetype` | USE1-MP:USE1_output_tokens_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.cache_read_per_million` | 0.1 |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_global_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.cache_write_per_million` | 2.5 |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_global_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.input_per_million` | 2 |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.input_usagetype` | USE1-MP:USE1_input_tokens_global_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.output_per_million` | 10 |
| `models.Anthropic.Claude Sonnet 5.5.global_standard.output_usagetype` | USE1-MP:USE1_output_tokens_global_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.standard.cache_read_per_million` | 0.11 |
| `models.Anthropic.Claude Sonnet 5.5.standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.standard.cache_write_per_million` | 2.75 |
| `models.Anthropic.Claude Sonnet 5.5.standard.cache_write_usagetype` | USE1-MP:USE1_cache_write_tokens_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.standard.input_per_million` | 2.2 |
| `models.Anthropic.Claude Sonnet 5.5.standard.input_usagetype` | USE1-MP:USE1_input_tokens_standard-Units |
| `models.Anthropic.Claude Sonnet 5.5.standard.output_per_million` | 11 |
| `models.Anthropic.Claude Sonnet 5.5.standard.output_usagetype` | USE1-MP:USE1_output_tokens_standard-Units |
| `models.Cohere.Command R+.standard.input_per_million` | 3 |
| `models.Cohere.Command R+.standard.input_usagetype` | USE1-MP:USE1_InputTokenCount-Units |
| `models.Cohere.Command R+.standard.output_per_million` | 15 |
| `models.Cohere.Command R+.standard.output_usagetype` | USE1-MP:USE1_OutputTokenCount-Units |
| `models.Cohere.Command R.standard.input_per_million` | 0.5 |
| `models.Cohere.Command R.standard.input_usagetype` | USE1-MP:USE1_InputTokenCount-Units |
| `models.Cohere.Command R.standard.output_per_million` | 1.5 |
| `models.Cohere.Command R.standard.output_usagetype` | USE1-MP:USE1_OutputTokenCount-Units |
| `models.DeepSeek.DeepSeek v3.2.batch.input_per_million` | 0.31 |
| `models.DeepSeek.DeepSeek v3.2.batch.input_usagetype` | USE1-deepseek.v3.2-input-tokens-batch |
| `models.DeepSeek.DeepSeek v3.2.batch.output_per_million` | 0.925 |
| `models.DeepSeek.DeepSeek v3.2.batch.output_usagetype` | USE1-deepseek.v3.2-mantle-output-tokens-batch |
| `models.DeepSeek.DeepSeek v3.2.standard.input_per_million` | 0.62 |
| `models.DeepSeek.DeepSeek v3.2.standard.input_usagetype` | USE1-deepseek.v3.2-input-tokens |
| `models.DeepSeek.DeepSeek v3.2.standard.output_per_million` | 1.85 |
| `models.DeepSeek.DeepSeek v3.2.standard.output_usagetype` | USE1-deepseek.v3.2-mantle-output-tokens-standard |
| `models.Google.Gemma 3 27B.batch.input_per_million` | 0.12 |
| `models.Google.Gemma 3 27B.batch.input_usagetype` | USE1-Gemma-3-27B-IT-input-tokens-batch |
| `models.Google.Gemma 3 27B.batch.output_per_million` | 0.19 |
| `models.Google.Gemma 3 27B.batch.output_usagetype` | USE1-Gemma-3-27B-IT-output-tokens-batch |
| `models.Google.Gemma 3 27B.standard.input_per_million` | 0.23 |
| `models.Google.Gemma 3 27B.standard.input_usagetype` | USE1-Gemma-3-27B-IT-input-tokens |
| `models.Google.Gemma 3 27B.standard.output_per_million` | 0.38 |
| `models.Google.Gemma 3 27B.standard.output_usagetype` | USE1-Gemma-3-27B-IT-output-tokens |
| `models.Meta.Llama 3.2 3B.standard.input_per_million` | 0.15 |
| `models.Meta.Llama 3.2 3B.standard.input_usagetype` | USE1-Llama3-2-3B-input-tokens |
| `models.Meta.Llama 3.2 3B.standard.output_per_million` | 0.15 |
| `models.Meta.Llama 3.2 3B.standard.output_usagetype` | USE1-Llama3-2-3B-output-tokens |
| `models.Meta.Llama 3.3 70B.batch.input_per_million` | 0.36 |
| `models.Meta.Llama 3.3 70B.batch.input_usagetype` | USE1-Llama3-3-70B-input-tokens-batch |
| `models.Meta.Llama 3.3 70B.batch.output_per_million` | 0.36 |
| `models.Meta.Llama 3.3 70B.batch.output_usagetype` | USE1-Llama3-3-70B-output-tokens-batch |
| `models.Meta.Llama 3.3 70B.standard.input_per_million` | 0.72 |
| `models.Meta.Llama 3.3 70B.standard.input_usagetype` | USE1-Llama3-3-70B-input-tokens |
| `models.Meta.Llama 3.3 70B.standard.output_per_million` | 0.72 |
| `models.Meta.Llama 3.3 70B.standard.output_usagetype` | USE1-Llama3-3-70B-output-tokens |
| `models.Meta.Llama 4 Maverick 17B.batch.input_per_million` | 0.12 |
| `models.Meta.Llama 4 Maverick 17B.batch.input_usagetype` | USE1-Llama4-Maverick-17B-input-tokens-batch |
| `models.Meta.Llama 4 Maverick 17B.batch.output_per_million` | 0.485 |
| `models.Meta.Llama 4 Maverick 17B.batch.output_usagetype` | USE1-Llama4-Maverick-17B-output-tokens-batch |
| `models.Meta.Llama 4 Maverick 17B.standard.input_per_million` | 0.24 |
| `models.Meta.Llama 4 Maverick 17B.standard.input_usagetype` | USE1-Llama4-Maverick-17B-input-tokens |
| `models.Meta.Llama 4 Maverick 17B.standard.output_per_million` | 0.97 |
| `models.Meta.Llama 4 Maverick 17B.standard.output_usagetype` | USE1-Llama4-Maverick-17B-output-tokens |
| `models.Mistral AI.Ministral 8B 3.0.batch.input_per_million` | 0.07 |
| `models.Mistral AI.Ministral 8B 3.0.batch.input_usagetype` | USE1-Ministral-3-8b-Instruct-input-tokens-batch |
| `models.Mistral AI.Ministral 8B 3.0.batch.output_per_million` | 0.07 |
| `models.Mistral AI.Ministral 8B 3.0.batch.output_usagetype` | USE1-Ministral-3-8b-Instruct-output-tokens-batch |
| `models.Mistral AI.Ministral 8B 3.0.standard.input_per_million` | 0.15 |
| `models.Mistral AI.Ministral 8B 3.0.standard.input_usagetype` | USE1-Ministral-3-8b-Instruct-input-tokens |
| `models.Mistral AI.Ministral 8B 3.0.standard.output_per_million` | 0.15 |
| `models.Mistral AI.Ministral 8B 3.0.standard.output_usagetype` | USE1-Ministral-3-8b-Instruct-output-tokens |
| `models.Mistral AI.Mistral Large 3.batch.input_per_million` | 0.25 |
| `models.Mistral AI.Mistral Large 3.batch.input_usagetype` | USE1-Mistral-Large-3-675b-Instruct-input-tokens-batch |
| `models.Mistral AI.Mistral Large 3.batch.output_per_million` | 0.75 |
| `models.Mistral AI.Mistral Large 3.batch.output_usagetype` | USE1-Mistral-Large-3-675b-Instruct-output-tokens-batch |
| `models.Mistral AI.Mistral Large 3.standard.input_per_million` | 0.5 |
| `models.Mistral AI.Mistral Large 3.standard.input_usagetype` | USE1-Mistral-Large-3-675b-Instruct-input-tokens |
| `models.Mistral AI.Mistral Large 3.standard.output_per_million` | 1.5 |
| `models.Mistral AI.Mistral Large 3.standard.output_usagetype` | USE1-Mistral-Large-3-675b-Instruct-output-tokens |
| `models.Moonshot AI.Kimi K3.batch.input_per_million` | 1.65 |
| `models.Moonshot AI.Kimi K3.batch.input_usagetype` | USE1-moonshotai.kimi-k3-mantle-input-tokens-batch |
| `models.Moonshot AI.Kimi K3.batch.output_per_million` | 8.25 |
| `models.Moonshot AI.Kimi K3.batch.output_usagetype` | USE1-moonshotai.kimi-k3-mantle-output-tokens-batch |
| `models.Moonshot AI.Kimi K3.global_standard.cache_read_per_million` | 0.3 |
| `models.Moonshot AI.Kimi K3.global_standard.cache_read_usagetype` | USE1-moonshotai.kimi-k3-mantle-cache-read-tokens-global-standard |
| `models.Moonshot AI.Kimi K3.global_standard.input_per_million` | 3 |
| `models.Moonshot AI.Kimi K3.global_standard.input_usagetype` | USE1-moonshotai.kimi-k3-mantle-input-tokens-global-standard |
| `models.Moonshot AI.Kimi K3.global_standard.output_per_million` | 15 |
| `models.Moonshot AI.Kimi K3.global_standard.output_usagetype` | USE1-moonshotai.kimi-k3-mantle-output-tokens-global-standard |
| `models.Moonshot AI.Kimi K3.standard.cache_read_per_million` | 0.33 |
| `models.Moonshot AI.Kimi K3.standard.cache_read_usagetype` | USE1-moonshotai.kimi-k3-mantle-cache-read-tokens-standard |
| `models.Moonshot AI.Kimi K3.standard.input_per_million` | 3.3 |
| `models.Moonshot AI.Kimi K3.standard.input_usagetype` | USE1-moonshotai.kimi-k3-mantle-input-tokens-standard |
| `models.Moonshot AI.Kimi K3.standard.output_per_million` | 16.5 |
| `models.Moonshot AI.Kimi K3.standard.output_usagetype` | USE1-moonshotai.kimi-k3-mantle-output-tokens-standard |
| `models.OpenAI.GPT-6.2 Sol.global_standard.cache_read_per_million` | 0.1 |
| `models.OpenAI.GPT-6.2 Sol.global_standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_global_standard-Units |
| `models.OpenAI.GPT-6.2 Sol.global_standard.input_per_million` | 2 |
| `models.OpenAI.GPT-6.2 Sol.global_standard.input_usagetype` | USE1-MP:USE1_input_tokens_global_standard-Units |
| `models.OpenAI.GPT-6.2 Sol.global_standard.output_per_million` | 10 |
| `models.OpenAI.GPT-6.2 Sol.global_standard.output_usagetype` | USE1-MP:USE1_output_tokens_global_standard-Units |
| `models.OpenAI.GPT-6.2 Sol.standard.cache_read_per_million` | 0.11 |
| `models.OpenAI.GPT-6.2 Sol.standard.cache_read_usagetype` | USE1-MP:USE1_cache_read_tokens_standard-Units |
| `models.OpenAI.GPT-6.2 Sol.standard.input_per_million` | 2.2 |
| `models.OpenAI.GPT-6.2 Sol.standard.input_usagetype` | USE1-MP:USE1_input_tokens_standard-Units |
| `models.OpenAI.GPT-6.2 Sol.standard.output_per_million` | 11 |
| `models.OpenAI.GPT-6.2 Sol.standard.output_usagetype` | USE1-MP:USE1_output_tokens_standard-Units |
| `models.OpenAI.gpt-oss-120b.batch.input_per_million` | 0.075 |
| `models.OpenAI.gpt-oss-120b.batch.input_usagetype` | USE1-gpt-oss-120b-input-tokens-batch |
| `models.OpenAI.gpt-oss-120b.batch.output_per_million` | 0.3 |
| `models.OpenAI.gpt-oss-120b.batch.output_usagetype` | USE1-gpt-oss-120b-output-tokens-batch |
| `models.OpenAI.gpt-oss-120b.standard.input_per_million` | 0.15 |
| `models.OpenAI.gpt-oss-120b.standard.input_usagetype` | USE1-gpt-oss-120b-input-tokens |
| `models.OpenAI.gpt-oss-120b.standard.output_per_million` | 0.6 |
| `models.OpenAI.gpt-oss-120b.standard.output_usagetype` | USE1-gpt-oss-120b-output-tokens |
| `models.OpenAI.gpt-oss-20b.batch.input_per_million` | 0.035 |
| `models.OpenAI.gpt-oss-20b.batch.input_usagetype` | USE1-gpt-oss-20b-input-tokens-batch |
| `models.OpenAI.gpt-oss-20b.batch.output_per_million` | 0.15 |
| `models.OpenAI.gpt-oss-20b.batch.output_usagetype` | USE1-gpt-oss-20b-output-tokens-batch |
| `models.OpenAI.gpt-oss-20b.standard.input_per_million` | 0.07 |
| `models.OpenAI.gpt-oss-20b.standard.input_usagetype` | USE1-gpt-oss-20b-input-tokens |
| `models.OpenAI.gpt-oss-20b.standard.output_per_million` | 0.3 |
| `models.OpenAI.gpt-oss-20b.standard.output_usagetype` | USE1-gpt-oss-20b-output-tokens |
| `models.xAI.Grok 4.7.batch.input_per_million` | 1.1 |
| `models.xAI.Grok 4.7.batch.input_usagetype` | USE1-xai.grok-4.7-mantle-input-tokens-batch |
| `models.xAI.Grok 4.7.batch.output_per_million` | 3.3 |
| `models.xAI.Grok 4.7.batch.output_usagetype` | USE1-xai.grok-4.7-mantle-output-tokens-batch |
| `models.xAI.Grok 4.7.global_standard.cache_read_per_million` | 0.5 |
| `models.xAI.Grok 4.7.global_standard.cache_read_usagetype` | USE1-xai.grok-4.7-mantle-cache-read-tokens-global-standard |
| `models.xAI.Grok 4.7.global_standard.input_per_million` | 2 |
| `models.xAI.Grok 4.7.global_standard.input_usagetype` | USE1-xai.grok-4.7-mantle-input-tokens-global-standard |
| `models.xAI.Grok 4.7.global_standard.output_per_million` | 6 |
| `models.xAI.Grok 4.7.global_standard.output_usagetype` | USE1-xai.grok-4.7-mantle-output-tokens-global-standard |
| `models.xAI.Grok 4.7.standard.cache_read_per_million` | 0.55 |
| `models.xAI.Grok 4.7.standard.cache_read_usagetype` | USE1-xai.grok-4.7-mantle-cache-read-tokens-standard |
| `models.xAI.Grok 4.7.standard.input_per_million` | 2.2 |
| `models.xAI.Grok 4.7.standard.input_usagetype` | USE1-xai.grok-4.7-mantle-input-tokens-standard |
| `models.xAI.Grok 4.7.standard.output_per_million` | 6.6 |
| `models.xAI.Grok 4.7.standard.output_usagetype` | USE1-xai.grok-4.7-mantle-output-tokens-standard |

### `cloudfront`

36 regions; 8 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `data_transfer_first_10tb_per_gb` | 0.085 |
| `data_transfer_next_100tb_per_gb` | 0.06 |
| `data_transfer_next_350tb_per_gb` | 0.04 |
| `data_transfer_next_40tb_per_gb` | 0.08 |
| `data_transfer_next_524tb_per_gb` | 0.03 |
| `data_transfer_over_1024tb_per_gb` | 0.025 |
| `data_transfer_over_5120tb_per_gb` | 0.02 |
| `requests_per_10000` | 0.01 |

### `cloudwatch`

36 regions; 9 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `alarms.composite_per_month` | 0.5 |
| `alarms.high_resolution_per_month` | 0.3 |
| `alarms.standard_per_month` | 0.1 |
| `api_requests.get_metric_data_per_thousand_metrics` | 0.01 |
| `api_requests.requests_per_thousand` | 0.01 |
| `custom_metrics.per_metric_month` | 0.3 |
| `custom_metrics.per_metric_month_above.10000` | 0.1 |
| `custom_metrics.per_metric_month_above.1000000` | 0.02 |
| `custom_metrics.per_metric_month_above.250000` | 0.05 |

### `cloudwatchlogs`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `ingestion_per_gb` | 0.5 |
| `storage_per_gb_month` | 0.03 |

### `dynamodb`

36 regions; 10 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `on_demand.read_request_per_million` | 0.125 |
| `on_demand.write_request_per_million` | 0.625 |
| `provisioned.read_capacity_unit_per_hour` | 0.00013 |
| `provisioned.write_capacity_unit_per_hour` | 0.00065 |
| `standard_ia.on_demand.read_request_per_million` | 0.155 |
| `standard_ia.on_demand.write_request_per_million` | 0.78 |
| `standard_ia.provisioned.read_capacity_unit_per_hour` | 0.00016 |
| `standard_ia.provisioned.write_capacity_unit_per_hour` | 0.00081 |
| `standard_ia.storage.gb_month_price` | 0.1 |
| `storage.gb_per_hour` | 0.000342 |

### `ebs`

36 regions; 16 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `gp2.gb_month_price` | 0.1 |
| `gp3.baseline_iops` | 3000 |
| `gp3.baseline_throughput_mbps` | 125 |
| `gp3.gb_month_price` | 0.08 |
| `gp3.iops_price_per_month` | 0.005 |
| `gp3.throughput_price_per_mbps_month` | 0.04 |
| `io1.gb_month_price` | 0.125 |
| `io1.iops_price_per_month` | 0.065 |
| `io2.gb_month_price` | 0.125 |
| `io2.iops_price_per_month` | 0.065 |
| `sc1.gb_month_price` | 0.015 |
| `snapshot.archive.early_delete_gb_month_price` | 0.0125 |
| `snapshot.archive.gb_month_price` | 0.0125 |
| `snapshot.archive.retrieval_price_per_gb` | 0.03 |
| `snapshot.standard.gb_month_price` | 0.05 |
| `st1.gb_month_price` | 0.045 |

### `ec2`

36 regions; 1288 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `a1.2xlarge.hourly_price` | 0.204 |
| `a1.4xlarge.hourly_price` | 0.408 |
| `a1.large.hourly_price` | 0.051 |
| `a1.medium.hourly_price` | 0.0255 |
| `a1.xlarge.hourly_price` | 0.102 |
| `c1.medium.hourly_price` | 0.13 |
| `c1.xlarge.hourly_price` | 0.52 |
| `c3.2xlarge.hourly_price` | 0.42 |
| `c3.4xlarge.hourly_price` | 0.84 |
| `c3.8xlarge.hourly_price` | 1.68 |
| `c3.large.hourly_price` | 0.105 |
| `c3.xlarge.hourly_price` | 0.21 |
| `c4.2xlarge.hourly_price` | 0.398 |
| `c4.4xlarge.hourly_price` | 0.796 |
| `c4.8xlarge.hourly_price` | 1.591 |
| `c4.large.hourly_price` | 0.1 |
| `c4.xlarge.hourly_price` | 0.199 |
| `c5.12xlarge.hourly_price` | 2.04 |
| `c5.18xlarge.hourly_price` | 3.06 |
| `c5.24xlarge.hourly_price` | 4.08 |
| `c5.2xlarge.hourly_price` | 0.34 |
| `c5.4xlarge.hourly_price` | 0.68 |
| `c5.9xlarge.hourly_price` | 1.53 |
| `c5.large.hourly_price` | 0.085 |
| `c5.xlarge.hourly_price` | 0.17 |
| `c5a.12xlarge.hourly_price` | 1.848 |
| `c5a.16xlarge.hourly_price` | 2.464 |
| `c5a.24xlarge.hourly_price` | 3.696 |
| `c5a.2xlarge.hourly_price` | 0.308 |
| `c5a.4xlarge.hourly_price` | 0.616 |
| `c5a.8xlarge.hourly_price` | 1.232 |
| `c5a.large.hourly_price` | 0.077 |
| `c5a.xlarge.hourly_price` | 0.154 |
| `c5ad.12xlarge.hourly_price` | 2.064 |
| `c5ad.16xlarge.hourly_price` | 2.752 |
| `c5ad.24xlarge.hourly_price` | 4.128 |
| `c5ad.2xlarge.hourly_price` | 0.344 |
| `c5ad.4xlarge.hourly_price` | 0.688 |
| `c5ad.8xlarge.hourly_price` | 1.376 |
| `c5ad.large.hourly_price` | 0.086 |
| `c5ad.xlarge.hourly_price` | 0.172 |
| `c5d.12xlarge.hourly_price` | 2.304 |
| `c5d.18xlarge.hourly_price` | 3.456 |
| `c5d.24xlarge.hourly_price` | 4.608 |
| `c5d.2xlarge.hourly_price` | 0.384 |
| `c5d.4xlarge.hourly_price` | 0.768 |
| `c5d.9xlarge.hourly_price` | 1.728 |
| `c5d.large.hourly_price` | 0.096 |
| `c5d.xlarge.hourly_price` | 0.192 |
| `c5n.18xlarge.hourly_price` | 3.888 |
| `c5n.2xlarge.hourly_price` | 0.432 |
| `c5n.4xlarge.hourly_price` | 0.864 |
| `c5n.9xlarge.hourly_price` | 1.944 |
| `c5n.large.hourly_price` | 0.108 |
| `c5n.xlarge.hourly_price` | 0.216 |
| `c6a.12xlarge.hourly_price` | 1.836 |
| `c6a.16xlarge.hourly_price` | 2.448 |
| `c6a.24xlarge.hourly_price` | 3.672 |
| `c6a.2xlarge.hourly_price` | 0.306 |
| `c6a.32xlarge.hourly_price` | 4.896 |
| `c6a.48xlarge.hourly_price` | 7.344 |
| `c6a.4xlarge.hourly_price` | 0.612 |
| `c6a.8xlarge.hourly_price` | 1.224 |
| `c6a.large.hourly_price` | 0.0765 |
| `c6a.xlarge.hourly_price` | 0.153 |
| `c6g.12xlarge.hourly_price` | 1.632 |
| `c6g.16xlarge.hourly_price` | 2.176 |
| `c6g.2xlarge.hourly_price` | 0.272 |
| `c6g.4xlarge.hourly_price` | 0.544 |
| `c6g.8xlarge.hourly_price` | 1.088 |
| `c6g.large.hourly_price` | 0.068 |
| `c6g.medium.hourly_price` | 0.034 |
| `c6g.xlarge.hourly_price` | 0.136 |
| `c6gd.12xlarge.hourly_price` | 1.8432 |
| `c6gd.16xlarge.hourly_price` | 2.4576 |
| `c6gd.2xlarge.hourly_price` | 0.3072 |
| `c6gd.4xlarge.hourly_price` | 0.6144 |
| `c6gd.8xlarge.hourly_price` | 1.2288 |
| `c6gd.large.hourly_price` | 0.0768 |
| `c6gd.medium.hourly_price` | 0.0384 |
| `c6gd.xlarge.hourly_price` | 0.1536 |
| `c6gn.12xlarge.hourly_price` | 2.0736 |
| `c6gn.16xlarge.hourly_price` | 2.7648 |
| `c6gn.2xlarge.hourly_price` | 0.3456 |
| `c6gn.4xlarge.hourly_price` | 0.6912 |
| `c6gn.8xlarge.hourly_price` | 1.3824 |
| `c6gn.large.hourly_price` | 0.0864 |
| `c6gn.medium.hourly_price` | 0.0432 |
| `c6gn.xlarge.hourly_price` | 0.1728 |
| `c6i.12xlarge.hourly_price` | 2.04 |
| `c6i.16xlarge.hourly_price` | 2.72 |
| `c6i.24xlarge.hourly_price` | 4.08 |
| `c6i.2xlarge.hourly_price` | 0.34 |
| `c6i.32xlarge.hourly_price` | 5.44 |
| `c6i.4xlarge.hourly_price` | 0.68 |
| `c6i.8xlarge.hourly_price` | 1.36 |
| `c6i.large.hourly_price` | 0.085 |
| `c6i.xlarge.hourly_price` | 0.17 |
| `c6id.12xlarge.hourly_price` | 2.4192 |
| `c6id.16xlarge.hourly_price` | 3.2256 |
| `c6id.24xlarge.hourly_price` | 4.8384 |
| `c6id.2xlarge.hourly_price` | 0.4032 |
| `c6id.32xlarge.hourly_price` | 6.4512 |
| `c6id.4xlarge.hourly_price` | 0.8064 |
| `c6id.8xlarge.hourly_price` | 1.6128 |
| `c6id.large.hourly_price` | 0.1008 |
| `c6id.xlarge.hourly_price` | 0.2016 |
| `c6in.12xlarge.hourly_price` | 2.7216 |
| `c6in.16xlarge.hourly_price` | 3.6288 |
| `c6in.24xlarge.hourly_price` | 5.4432 |
| `c6in.2xlarge.hourly_price` | 0.4536 |
| `c6in.32xlarge.hourly_price` | 7.2576 |
| `c6in.4xlarge.hourly_price` | 0.9072 |
| `c6in.8xlarge.hourly_price` | 1.8144 |
| `c6in.large.hourly_price` | 0.1134 |
| `c6in.xlarge.hourly_price` | 0.2268 |
| `c7a.12xlarge.hourly_price` | 2.46336 |
| `c7a.16xlarge.hourly_price` | 3.28448 |
| `c7a.24xlarge.hourly_price` | 4.92672 |
| `c7a.2xlarge.hourly_price` | 0.41056 |
| `c7a.32xlarge.hourly_price` | 6.56896 |
| `c7a.48xlarge.hourly_price` | 9.85344 |
| `c7a.4xlarge.hourly_price` | 0.82112 |
| `c7a.8xlarge.hourly_price` | 1.64224 |
| `c7a.large.hourly_price` | 0.10264 |
| `c7a.medium.hourly_price` | 0.05132 |
| `c7a.xlarge.hourly_price` | 0.20528 |
| `c7g.12xlarge.hourly_price` | 1.74 |
| `c7g.16xlarge.hourly_price` | 2.32 |
| `c7g.2xlarge.hourly_price` | 0.29 |
| `c7g.4xlarge.hourly_price` | 0.58 |
| `c7g.8xlarge.hourly_price` | 1.16 |
| `c7g.large.hourly_price` | 0.0725 |
| `c7g.medium.hourly_price` | 0.0363 |
| `c7g.xlarge.hourly_price` | 0.145 |
| `c7gd.12xlarge.hourly_price` | 2.1773 |
| `c7gd.16xlarge.hourly_price` | 2.903 |
| `c7gd.2xlarge.hourly_price` | 0.3629 |
| `c7gd.4xlarge.hourly_price` | 0.7258 |
| `c7gd.8xlarge.hourly_price` | 1.4515 |
| `c7gd.large.hourly_price` | 0.0907 |
| `c7gd.medium.hourly_price` | 0.0454 |
| `c7gd.xlarge.hourly_price` | 0.1814 |
| `c7gn.12xlarge.hourly_price` | 2.9952 |
| `c7gn.16xlarge.hourly_price` | 3.9936 |
| `c7gn.2xlarge.hourly_price` | 0.4992 |
| `c7gn.4xlarge.hourly_price` | 0.9984 |
| `c7gn.8xlarge.hourly_price` | 1.9968 |
| `c7gn.large.hourly_price` | 0.1248 |
| `c7gn.medium.hourly_price` | 0.0624 |
| `c7gn.xlarge.hourly_price` | 0.2496 |
| `c7i-flex.12xlarge.hourly_price` | 2.0349 |
| `c7i-flex.16xlarge.hourly_price` | 2.7132 |
| `c7i-flex.2xlarge.hourly_price` | 0.33915 |
| `c7i-flex.4xlarge.hourly_price` | 0.6783 |
| `c7i-flex.8xlarge.hourly_price` | 1.3566 |
| `c7i-flex.large.hourly_price` | 0.08479 |
| `c7i-flex.xlarge.hourly_price` | 0.16958 |
| `c7i.12xlarge.hourly_price` | 2.142 |
| `c7i.16xlarge.hourly_price` | 2.856 |
| `c7i.24xlarge.hourly_price` | 4.284 |
| `c7i.2xlarge.hourly_price` | 0.357 |
| `c7i.48xlarge.hourly_price` | 8.568 |
| `c7i.4xlarge.hourly_price` | 0.714 |
| `c7i.8xlarge.hourly_price` | 1.428 |
| `c7i.large.hourly_price` | 0.08925 |
| `c7i.xlarge.hourly_price` | 0.1785 |
| `c8a.12xlarge.hourly_price` | 2.58648 |
| `c8a.16xlarge.hourly_price` | 3.44864 |
| `c8a.24xlarge.hourly_price` | 5.17296 |
| `c8a.2xlarge.hourly_price` | 0.43108 |
| `c8a.48xlarge.hourly_price` | 10.3459 |
| `c8a.4xlarge.hourly_price` | 0.86216 |
| `c8a.8xlarge.hourly_price` | 1.72432 |
| `c8a.large.hourly_price` | 0.10777 |
| `c8a.medium.hourly_price` | 0.05389 |
| `c8a.xlarge.hourly_price` | 0.21554 |
| `c8g.12xlarge.hourly_price` | 1.91424 |
| `c8g.16xlarge.hourly_price` | 2.55232 |
| `c8g.24xlarge.hourly_price` | 3.82848 |
| `c8g.2xlarge.hourly_price` | 0.31904 |
| `c8g.48xlarge.hourly_price` | 7.65696 |
| `c8g.4xlarge.hourly_price` | 0.63808 |
| `c8g.8xlarge.hourly_price` | 1.27616 |
| `c8g.large.hourly_price` | 0.07976 |
| `c8g.medium.hourly_price` | 0.03988 |
| `c8g.xlarge.hourly_price` | 0.15952 |
| `c8gb.12xlarge.hourly_price` | 2.844 |
| `c8gb.16xlarge.hourly_price` | 3.792 |
| `c8gb.24xlarge.hourly_price` | 5.688 |
| `c8gb.2xlarge.hourly_price` | 0.474 |
| `c8gb.48xlarge.hourly_price` | 11.376 |
| `c8gb.4xlarge.hourly_price` | 0.948 |
| `c8gb.8xlarge.hourly_price` | 1.896 |
| `c8gb.large.hourly_price` | 0.1185 |
| `c8gb.medium.hourly_price` | 0.05925 |
| `c8gb.xlarge.hourly_price` | 0.237 |
| `c8gd.12xlarge.hourly_price` | 2.35152 |
| `c8gd.16xlarge.hourly_price` | 3.13536 |
| `c8gd.24xlarge.hourly_price` | 4.70304 |
| `c8gd.2xlarge.hourly_price` | 0.39192 |
| `c8gd.48xlarge.hourly_price` | 9.40608 |
| `c8gd.4xlarge.hourly_price` | 0.78384 |
| `c8gd.8xlarge.hourly_price` | 1.56768 |
| `c8gd.large.hourly_price` | 0.09798 |
| `c8gd.medium.hourly_price` | 0.04899 |
| `c8gd.xlarge.hourly_price` | 0.19596 |
| `c8gn.12xlarge.hourly_price` | 2.844 |
| `c8gn.16xlarge.hourly_price` | 3.792 |
| `c8gn.24xlarge.hourly_price` | 5.688 |
| `c8gn.2xlarge.hourly_price` | 0.474 |
| `c8gn.48xlarge.hourly_price` | 11.376 |
| `c8gn.4xlarge.hourly_price` | 0.948 |
| `c8gn.8xlarge.hourly_price` | 1.896 |
| `c8gn.large.hourly_price` | 0.1185 |
| `c8gn.medium.hourly_price` | 0.0593 |
| `c8gn.xlarge.hourly_price` | 0.237 |
| `c8i-flex.12xlarge.hourly_price` | 2.13648 |
| `c8i-flex.16xlarge.hourly_price` | 2.84864 |
| `c8i-flex.2xlarge.hourly_price` | 0.35608 |
| `c8i-flex.4xlarge.hourly_price` | 0.71216 |
| `c8i-flex.8xlarge.hourly_price` | 1.42432 |
| `c8i-flex.large.hourly_price` | 0.08902 |
| `c8i-flex.xlarge.hourly_price` | 0.17804 |
| `c8i.12xlarge.hourly_price` | 2.24904 |
| `c8i.16xlarge.hourly_price` | 2.99872 |
| `c8i.24xlarge.hourly_price` | 4.49808 |
| `c8i.2xlarge.hourly_price` | 0.37484 |
| `c8i.32xlarge.hourly_price` | 5.99744 |
| `c8i.48xlarge.hourly_price` | 8.99616 |
| `c8i.4xlarge.hourly_price` | 0.74968 |
| `c8i.8xlarge.hourly_price` | 1.49936 |
| `c8i.96xlarge.hourly_price` | 17.9923 |
| `c8i.large.hourly_price` | 0.09371 |
| `c8i.xlarge.hourly_price` | 0.18742 |
| `c8ib.12xlarge.hourly_price` | 3.26592 |
| `c8ib.16xlarge.hourly_price` | 4.35456 |
| `c8ib.24xlarge.hourly_price` | 6.53184 |
| `c8ib.2xlarge.hourly_price` | 0.54432 |
| `c8ib.32xlarge.hourly_price` | 8.70912 |
| `c8ib.48xlarge.hourly_price` | 13.0637 |
| `c8ib.4xlarge.hourly_price` | 1.08864 |
| `c8ib.8xlarge.hourly_price` | 2.17728 |
| `c8ib.96xlarge.hourly_price` | 26.1274 |
| `c8ib.large.hourly_price` | 0.13608 |
| `c8ib.xlarge.hourly_price` | 0.27216 |
| `c8id.12xlarge.hourly_price` | 2.66112 |
| `c8id.16xlarge.hourly_price` | 3.54816 |
| `c8id.24xlarge.hourly_price` | 5.32224 |
| `c8id.2xlarge.hourly_price` | 0.44352 |
| `c8id.32xlarge.hourly_price` | 7.09632 |
| `c8id.48xlarge.hourly_price` | 10.6445 |
| `c8id.4xlarge.hourly_price` | 0.88704 |
| `c8id.8xlarge.hourly_price` | 1.77408 |
| `c8id.96xlarge.hourly_price` | 21.289 |
| `c8id.large.hourly_price` | 0.11088 |
| `c8id.xlarge.hourly_price` | 0.22176 |
| `c8in.12xlarge.hourly_price` | 3.26592 |
| `c8in.16xlarge.hourly_price` | 4.35456 |
| `c8in.24xlarge.hourly_price` | 6.53184 |
| `c8in.2xlarge.hourly_price` | 0.54432 |
| `c8in.32xlarge.hourly_price` | 8.70912 |
| `c8in.48xlarge.hourly_price` | 13.0637 |
| `c8in.4xlarge.hourly_price` | 1.08864 |
| `c8in.8xlarge.hourly_price` | 2.17728 |
| `c8in.96xlarge.hourly_price` | 26.1274 |
| `c8in.large.hourly_price` | 0.13608 |
| `c8in.xlarge.hourly_price` | 0.27216 |
| `c8ine.12xlarge.hourly_price` | 4.0824 |
| `c8ine.2xlarge.hourly_price` | 0.6804 |
| `c8ine.4xlarge.hourly_price` | 1.3608 |
| `c8ine.8xlarge.hourly_price` | 2.7216 |
| `c8ine.large.hourly_price` | 0.1701 |
| `c8ine.xlarge.hourly_price` | 0.3402 |
| `c9g.12xlarge.hourly_price` | 2.08656 |
| `c9g.16xlarge.hourly_price` | 2.78208 |
| `c9g.24xlarge.hourly_price` | 4.17312 |
| `c9g.2xlarge.hourly_price` | 0.34776 |
| `c9g.48xlarge.hourly_price` | 8.34624 |
| `c9g.4xlarge.hourly_price` | 0.69552 |
| `c9g.8xlarge.hourly_price` | 1.39104 |
| `c9g.large.hourly_price` | 0.08694 |
| `c9g.medium.hourly_price` | 0.04347 |
| `c9g.xlarge.hourly_price` | 0.17388 |
| `c9gd.12xlarge.hourly_price` | 2.5632 |
| `c9gd.16xlarge.hourly_price` | 3.4176 |
| `c9gd.24xlarge.hourly_price` | 5.1264 |
| `c9gd.2xlarge.hourly_price` | 0.4272 |
| `c9gd.48xlarge.hourly_price` | 10.2528 |
| `c9gd.4xlarge.hourly_price` | 0.8544 |
| `c9gd.8xlarge.hourly_price` | 1.7088 |
| `c9gd.large.hourly_price` | 0.1068 |
| `c9gd.medium.hourly_price` | 0.0534 |
| `c9gd.xlarge.hourly_price` | 0.2136 |
| `cr1.8xlarge.hourly_price` | 3.5 |
| `d2.2xlarge.hourly_price` | 1.38 |
| `d2.4xlarge.hourly_price` | 2.76 |
| `d2.8xlarge.hourly_price` | 5.52 |
| `d2.xlarge.hourly_price` | 0.69 |
| `d3.2xlarge.hourly_price` | 0.999 |
| `d3.4xlarge.hourly_price` | 1.998 |
| `d3.8xlarge.hourly_price` | 3.99552 |
| `d3.xlarge.hourly_price` | 0.499 |
| `d3en.12xlarge.hourly_price` | 6.30864 |
| `d3en.2xlarge.hourly_price` | 1.051 |
| `d3en.4xlarge.hourly_price` | 2.103 |
| `d3en.6xlarge.hourly_price` | 3.154 |
| `d3en.8xlarge.hourly_price` | 4.20576 |
| `d3en.xlarge.hourly_price` | 0.526 |
| `dl1.24xlarge.hourly_price` | 13.109 |
| `f1.16xlarge.hourly_price` | 13.2 |
| `f1.2xlarge.hourly_price` | 1.65 |
| `f1.4xlarge.hourly_price` | 3.3 |
| `f2.12xlarge.hourly_price` | 3.96 |
| `f2.48xlarge.hourly_price` | 15.84 |
| `f2.6xlarge.hourly_price` | 1.98 |
| `g2.2xlarge.hourly_price` | 0.65 |
| `g2.8xlarge.hourly_price` | 2.6 |
| `g3.16xlarge.hourly_price` | 4.56 |
| `g3.4xlarge.hourly_price` | 1.14 |
| `g3.8xlarge.hourly_price` | 2.28 |
| `g3s.xlarge.hourly_price` | 0.75 |
| `g4ad.16xlarge.hourly_price` | 3.468 |
| `g4ad.2xlarge.hourly_price` | 0.54117 |
| `g4ad.4xlarge.hourly_price` | 0.867 |
| `g4ad.8xlarge.hourly_price` | 1.734 |
| `g4ad.xlarge.hourly_price` | 0.37853 |
| `g4dn.12xlarge.hourly_price` | 3.912 |
| `g4dn.16xlarge.hourly_price` | 4.352 |
| `g4dn.2xlarge.hourly_price` | 0.752 |
| `g4dn.4xlarge.hourly_price` | 1.204 |
| `g4dn.8xlarge.hourly_price` | 2.176 |
| `g4dn.xlarge.hourly_price` | 0.526 |
| `g5.12xlarge.hourly_price` | 5.672 |
| `g5.16xlarge.hourly_price` | 4.096 |
| `g5.24xlarge.hourly_price` | 8.144 |
| `g5.2xlarge.hourly_price` | 1.212 |
| `g5.48xlarge.hourly_price` | 16.288 |
| `g5.4xlarge.hourly_price` | 1.624 |
| `g5.8xlarge.hourly_price` | 2.448 |
| `g5.xlarge.hourly_price` | 1.006 |
| `g5g.16xlarge.hourly_price` | 2.744 |
| `g5g.2xlarge.hourly_price` | 0.556 |
| `g5g.4xlarge.hourly_price` | 0.828 |
| `g5g.8xlarge.hourly_price` | 1.372 |
| `g5g.xlarge.hourly_price` | 0.42 |
| `g6.12xlarge.hourly_price` | 4.6016 |
| `g6.16xlarge.hourly_price` | 3.3968 |
| `g6.24xlarge.hourly_price` | 6.6752 |
| `g6.2xlarge.hourly_price` | 0.9776 |
| `g6.48xlarge.hourly_price` | 13.3504 |
| `g6.4xlarge.hourly_price` | 1.3232 |
| `g6.8xlarge.hourly_price` | 2.0144 |
| `g6.xlarge.hourly_price` | 0.8048 |
| `g6e.12xlarge.hourly_price` | 10.4926 |
| `g6e.16xlarge.hourly_price` | 7.57719 |
| `g6e.24xlarge.hourly_price` | 15.0656 |
| `g6e.2xlarge.hourly_price` | 2.24208 |
| `g6e.48xlarge.hourly_price` | 30.1312 |
| `g6e.4xlarge.hourly_price` | 3.00424 |
| `g6e.8xlarge.hourly_price` | 4.52856 |
| `g6e.xlarge.hourly_price` | 1.861 |
| `g6f.2xlarge.hourly_price` | 0.475 |
| `g6f.4xlarge.hourly_price` | 0.95 |
| `g6f.large.hourly_price` | 0.202 |
| `g6f.xlarge.hourly_price` | 0.2375 |
| `g7.12xlarge.hourly_price` | 7.12832 |
| `g7.24xlarge.hourly_price` | 14.2566 |
| `g7.2xlarge.hourly_price` | 2.52 |
| `g7.48xlarge.hourly_price` | 28.5133 |
| `g7.4xlarge.hourly_price` | 3.04208 |
| `g7.8xlarge.hourly_price` | 4.08624 |
| `g7e.12xlarge.hourly_price` | 8.28608 |
| `g7e.24xlarge.hourly_price` | 16.5722 |
| `g7e.2xlarge.hourly_price` | 3.36312 |
| `g7e.48xlarge.hourly_price` | 33.1443 |
| `g7e.4xlarge.hourly_price` | 3.99816 |
| `g7e.8xlarge.hourly_price` | 5.26824 |
| `gr6.4xlarge.hourly_price` | 1.5392 |
| `gr6.8xlarge.hourly_price` | 2.4464 |
| `gr6f.4xlarge.hourly_price` | 1.066 |
| `h1.16xlarge.hourly_price` | 3.744 |
| `h1.2xlarge.hourly_price` | 0.468 |
| `h1.4xlarge.hourly_price` | 0.936 |
| `h1.8xlarge.hourly_price` | 1.872 |
| `hpc7g.16xlarge.hourly_price` | 1.6832 |
| `hpc7g.4xlarge.hourly_price` | 1.6832 |
| `hpc7g.8xlarge.hourly_price` | 1.6832 |
| `i2.2xlarge.hourly_price` | 1.705 |
| `i2.4xlarge.hourly_price` | 3.41 |
| `i2.8xlarge.hourly_price` | 6.82 |
| `i2.xlarge.hourly_price` | 0.853 |
| `i3.16xlarge.hourly_price` | 4.992 |
| `i3.2xlarge.hourly_price` | 0.624 |
| `i3.4xlarge.hourly_price` | 1.248 |
| `i3.8xlarge.hourly_price` | 2.496 |
| `i3.large.hourly_price` | 0.156 |
| `i3.xlarge.hourly_price` | 0.312 |
| `i3en.12xlarge.hourly_price` | 5.424 |
| `i3en.24xlarge.hourly_price` | 10.848 |
| `i3en.2xlarge.hourly_price` | 0.904 |
| `i3en.3xlarge.hourly_price` | 1.356 |
| `i3en.6xlarge.hourly_price` | 2.712 |
| `i3en.large.hourly_price` | 0.226 |
| `i3en.xlarge.hourly_price` | 0.452 |
| `i4g.16xlarge.hourly_price` | 4.94208 |
| `i4g.2xlarge.hourly_price` | 0.61776 |
| `i4g.4xlarge.hourly_price` | 1.23552 |
| `i4g.8xlarge.hourly_price` | 2.47104 |
| `i4g.large.hourly_price` | 0.15444 |
| `i4g.xlarge.hourly_price` | 0.30888 |
| `i4i.12xlarge.hourly_price` | 4.118 |
| `i4i.16xlarge.hourly_price` | 5.491 |
| `i4i.24xlarge.hourly_price` | 8.2368 |
| `i4i.2xlarge.hourly_price` | 0.686 |
| `i4i.32xlarge.hourly_price` | 10.9824 |
| `i4i.4xlarge.hourly_price` | 1.373 |
| `i4i.8xlarge.hourly_price` | 2.746 |
| `i4i.large.hourly_price` | 0.172 |
| `i4i.xlarge.hourly_price` | 0.343 |
| `i7i.12xlarge.hourly_price` | 4.5302 |
| `i7i.16xlarge.hourly_price` | 6.0403 |
| `i7i.24xlarge.hourly_price` | 9.0605 |
| `i7i.2xlarge.hourly_price` | 0.755 |
| `i7i.48xlarge.hourly_price` | 18.121 |
| `i7i.4xlarge.hourly_price` | 1.5101 |
| `i7i.8xlarge.hourly_price` | 3.0202 |
| `i7i.large.hourly_price` | 0.1888 |
| `i7i.xlarge.hourly_price` | 0.3775 |
| `i7ie.12xlarge.hourly_price` | 6.2376 |
| `i7ie.18xlarge.hourly_price` | 9.3564 |
| `i7ie.24xlarge.hourly_price` | 12.4752 |
| `i7ie.2xlarge.hourly_price` | 1.0396 |
| `i7ie.3xlarge.hourly_price` | 1.5594 |
| `i7ie.48xlarge.hourly_price` | 24.9504 |
| `i7ie.6xlarge.hourly_price` | 3.1188 |
| `i7ie.large.hourly_price` | 0.2599 |
| `i7ie.xlarge.hourly_price` | 0.5198 |
| `i8g.12xlarge.hourly_price` | 4.1184 |
| `i8g.16xlarge.hourly_price` | 5.4912 |
| `i8g.24xlarge.hourly_price` | 8.2368 |
| `i8g.2xlarge.hourly_price` | 0.6864 |
| `i8g.48xlarge.hourly_price` | 16.4736 |
| `i8g.4xlarge.hourly_price` | 1.3728 |
| `i8g.8xlarge.hourly_price` | 2.7456 |
| `i8g.large.hourly_price` | 0.1716 |
| `i8g.xlarge.hourly_price` | 0.3432 |
| `i8ge.12xlarge.hourly_price` | 5.6952 |
| `i8ge.18xlarge.hourly_price` | 8.5428 |
| `i8ge.24xlarge.hourly_price` | 11.3904 |
| `i8ge.2xlarge.hourly_price` | 0.9492 |
| `i8ge.3xlarge.hourly_price` | 1.4238 |
| `i8ge.48xlarge.hourly_price` | 22.7808 |
| `i8ge.6xlarge.hourly_price` | 2.8476 |
| `i8ge.large.hourly_price` | 0.2373 |
| `i8ge.xlarge.hourly_price` | 0.4746 |
| `i9g.12xlarge.hourly_price` | 4.9416 |
| `i9g.16xlarge.hourly_price` | 6.5888 |
| `i9g.24xlarge.hourly_price` | 9.8832 |
| `i9g.2xlarge.hourly_price` | 0.8236 |
| `i9g.48xlarge.hourly_price` | 19.7664 |
| `i9g.4xlarge.hourly_price` | 1.6472 |
| `i9g.8xlarge.hourly_price` | 3.2944 |
| `i9g.large.hourly_price` | 0.2059 |
| `i9g.xlarge.hourly_price` | 0.4118 |
| `i9ge.12xlarge.hourly_price` | 6.5496 |
| `i9ge.18xlarge.hourly_price` | 9.8244 |
| `i9ge.24xlarge.hourly_price` | 13.0992 |
| `i9ge.2xlarge.hourly_price` | 1.0916 |
| `i9ge.3xlarge.hourly_price` | 1.6374 |
| `i9ge.48xlarge.hourly_price` | 26.1984 |
| `i9ge.6xlarge.hourly_price` | 3.2748 |
| `i9ge.large.hourly_price` | 0.2729 |
| `i9ge.xlarge.hourly_price` | 0.5458 |
| `im4gn.16xlarge.hourly_price` | 5.82067 |
| `im4gn.2xlarge.hourly_price` | 0.72758 |
| `im4gn.4xlarge.hourly_price` | 1.45517 |
| `im4gn.8xlarge.hourly_price` | 2.91034 |
| `im4gn.large.hourly_price` | 0.1819 |
| `im4gn.xlarge.hourly_price` | 0.36379 |
| `inf1.24xlarge.hourly_price` | 4.721 |
| `inf1.2xlarge.hourly_price` | 0.362 |
| `inf1.6xlarge.hourly_price` | 1.18 |
| `inf1.xlarge.hourly_price` | 0.228 |
| `inf2.24xlarge.hourly_price` | 6.49063 |
| `inf2.48xlarge.hourly_price` | 12.9813 |
| `inf2.8xlarge.hourly_price` | 1.96786 |
| `inf2.xlarge.hourly_price` | 0.7582 |
| `is4gen.2xlarge.hourly_price` | 1.1526 |
| `is4gen.4xlarge.hourly_price` | 2.3052 |
| `is4gen.8xlarge.hourly_price` | 4.6104 |
| `is4gen.large.hourly_price` | 0.28815 |
| `is4gen.medium.hourly_price` | 0.14408 |
| `is4gen.xlarge.hourly_price` | 0.5763 |
| `m1.large.hourly_price` | 0.175 |
| `m1.medium.hourly_price` | 0.087 |
| `m1.small.hourly_price` | 0.044 |
| `m1.xlarge.hourly_price` | 0.35 |
| `m2.2xlarge.hourly_price` | 0.49 |
| `m2.4xlarge.hourly_price` | 0.98 |
| `m2.xlarge.hourly_price` | 0.245 |
| `m3.2xlarge.hourly_price` | 0.532 |
| `m3.large.hourly_price` | 0.133 |
| `m3.medium.hourly_price` | 0.067 |
| `m3.xlarge.hourly_price` | 0.266 |
| `m4.10xlarge.hourly_price` | 2 |
| `m4.16xlarge.hourly_price` | 3.2 |
| `m4.2xlarge.hourly_price` | 0.4 |
| `m4.4xlarge.hourly_price` | 0.8 |
| `m4.large.hourly_price` | 0.1 |
| `m4.xlarge.hourly_price` | 0.2 |
| `m5.12xlarge.hourly_price` | 2.304 |
| `m5.16xlarge.hourly_price` | 3.072 |
| `m5.24xlarge.hourly_price` | 4.608 |
| `m5.2xlarge.hourly_price` | 0.384 |
| `m5.4xlarge.hourly_price` | 0.768 |
| `m5.8xlarge.hourly_price` | 1.536 |
| `m5.large.hourly_price` | 0.096 |
| `m5.xlarge.hourly_price` | 0.192 |
| `m5a.12xlarge.hourly_price` | 2.064 |
| `m5a.16xlarge.hourly_price` | 2.752 |
| `m5a.24xlarge.hourly_price` | 4.128 |
| `m5a.2xlarge.hourly_price` | 0.344 |
| `m5a.4xlarge.hourly_price` | 0.688 |
| `m5a.8xlarge.hourly_price` | 1.376 |
| `m5a.large.hourly_price` | 0.086 |
| `m5a.xlarge.hourly_price` | 0.172 |
| `m5ad.12xlarge.hourly_price` | 2.472 |
| `m5ad.16xlarge.hourly_price` | 3.296 |
| `m5ad.24xlarge.hourly_price` | 4.944 |
| `m5ad.2xlarge.hourly_price` | 0.412 |
| `m5ad.4xlarge.hourly_price` | 0.824 |
| `m5ad.8xlarge.hourly_price` | 1.648 |
| `m5ad.large.hourly_price` | 0.103 |
| `m5ad.xlarge.hourly_price` | 0.206 |
| `m5d.12xlarge.hourly_price` | 2.712 |
| `m5d.16xlarge.hourly_price` | 3.616 |
| `m5d.24xlarge.hourly_price` | 5.424 |
| `m5d.2xlarge.hourly_price` | 0.452 |
| `m5d.4xlarge.hourly_price` | 0.904 |
| `m5d.8xlarge.hourly_price` | 1.808 |
| `m5d.large.hourly_price` | 0.113 |
| `m5d.xlarge.hourly_price` | 0.226 |
| `m5dn.12xlarge.hourly_price` | 3.264 |
| `m5dn.16xlarge.hourly_price` | 4.352 |
| `m5dn.24xlarge.hourly_price` | 6.528 |
| `m5dn.2xlarge.hourly_price` | 0.544 |
| `m5dn.4xlarge.hourly_price` | 1.088 |
| `m5dn.8xlarge.hourly_price` | 2.176 |
| `m5dn.large.hourly_price` | 0.136 |
| `m5dn.xlarge.hourly_price` | 0.272 |
| `m5n.12xlarge.hourly_price` | 2.856 |
| `m5n.16xlarge.hourly_price` | 3.808 |
| `m5n.24xlarge.hourly_price` | 5.712 |
| `m5n.2xlarge.hourly_price` | 0.476 |
| `m5n.4xlarge.hourly_price` | 0.952 |
| `m5n.8xlarge.hourly_price` | 1.904 |
| `m5n.large.hourly_price` | 0.119 |
| `m5n.xlarge.hourly_price` | 0.238 |
| `m5zn.12xlarge.hourly_price` | 3.9641 |
| `m5zn.2xlarge.hourly_price` | 0.6607 |
| `m5zn.3xlarge.hourly_price` | 0.991 |
| `m5zn.6xlarge.hourly_price` | 1.982 |
| `m5zn.large.hourly_price` | 0.1652 |
| `m5zn.xlarge.hourly_price` | 0.3303 |
| `m6a.12xlarge.hourly_price` | 2.0736 |
| `m6a.16xlarge.hourly_price` | 2.7648 |
| `m6a.24xlarge.hourly_price` | 4.1472 |
| `m6a.2xlarge.hourly_price` | 0.3456 |
| `m6a.32xlarge.hourly_price` | 5.5296 |
| `m6a.48xlarge.hourly_price` | 8.2944 |
| `m6a.4xlarge.hourly_price` | 0.6912 |
| `m6a.8xlarge.hourly_price` | 1.3824 |
| `m6a.large.hourly_price` | 0.0864 |
| `m6a.xlarge.hourly_price` | 0.1728 |
| `m6g.12xlarge.hourly_price` | 1.848 |
| `m6g.16xlarge.hourly_price` | 2.464 |
| `m6g.2xlarge.hourly_price` | 0.308 |
| `m6g.4xlarge.hourly_price` | 0.616 |
| `m6g.8xlarge.hourly_price` | 1.232 |
| `m6g.large.hourly_price` | 0.077 |
| `m6g.medium.hourly_price` | 0.0385 |
| `m6g.xlarge.hourly_price` | 0.154 |
| `m6gd.12xlarge.hourly_price` | 2.1696 |
| `m6gd.16xlarge.hourly_price` | 2.8928 |
| `m6gd.2xlarge.hourly_price` | 0.3616 |
| `m6gd.4xlarge.hourly_price` | 0.7232 |
| `m6gd.8xlarge.hourly_price` | 1.4464 |
| `m6gd.large.hourly_price` | 0.0904 |
| `m6gd.medium.hourly_price` | 0.0452 |
| `m6gd.xlarge.hourly_price` | 0.1808 |
| `m6i.12xlarge.hourly_price` | 2.304 |
| `m6i.16xlarge.hourly_price` | 3.072 |
| `m6i.24xlarge.hourly_price` | 4.608 |
| `m6i.2xlarge.hourly_price` | 0.384 |
| `m6i.32xlarge.hourly_price` | 6.144 |
| `m6i.4xlarge.hourly_price` | 0.768 |
| `m6i.8xlarge.hourly_price` | 1.536 |
| `m6i.large.hourly_price` | 0.096 |
| `m6i.xlarge.hourly_price` | 0.192 |
| `m6id.12xlarge.hourly_price` | 2.8476 |
| `m6id.16xlarge.hourly_price` | 3.7968 |
| `m6id.24xlarge.hourly_price` | 5.6952 |
| `m6id.2xlarge.hourly_price` | 0.4746 |
| `m6id.32xlarge.hourly_price` | 7.5936 |
| `m6id.4xlarge.hourly_price` | 0.9492 |
| `m6id.8xlarge.hourly_price` | 1.8984 |
| `m6id.large.hourly_price` | 0.11865 |
| `m6id.xlarge.hourly_price` | 0.2373 |
| `m6idn.12xlarge.hourly_price` | 3.81888 |
| `m6idn.16xlarge.hourly_price` | 5.09184 |
| `m6idn.24xlarge.hourly_price` | 7.63776 |
| `m6idn.2xlarge.hourly_price` | 0.63648 |
| `m6idn.32xlarge.hourly_price` | 10.1837 |
| `m6idn.4xlarge.hourly_price` | 1.27296 |
| `m6idn.8xlarge.hourly_price` | 2.54592 |
| `m6idn.large.hourly_price` | 0.15912 |
| `m6idn.xlarge.hourly_price` | 0.31824 |
| `m6in.12xlarge.hourly_price` | 3.34152 |
| `m6in.16xlarge.hourly_price` | 4.45536 |
| `m6in.24xlarge.hourly_price` | 6.68304 |
| `m6in.2xlarge.hourly_price` | 0.55692 |
| `m6in.32xlarge.hourly_price` | 8.91072 |
| `m6in.4xlarge.hourly_price` | 1.11384 |
| `m6in.8xlarge.hourly_price` | 2.22768 |
| `m6in.large.hourly_price` | 0.13923 |
| `m6in.xlarge.hourly_price` | 0.27846 |
| `m7a.12xlarge.hourly_price` | 2.78208 |
| `m7a.16xlarge.hourly_price` | 3.70944 |
| `m7a.24xlarge.hourly_price` | 5.56416 |
| `m7a.2xlarge.hourly_price` | 0.46368 |
| `m7a.32xlarge.hourly_price` | 7.41888 |
| `m7a.48xlarge.hourly_price` | 11.1283 |
| `m7a.4xlarge.hourly_price` | 0.92736 |
| `m7a.8xlarge.hourly_price` | 1.85472 |
| `m7a.large.hourly_price` | 0.11592 |
| `m7a.medium.hourly_price` | 0.05796 |
| `m7a.xlarge.hourly_price` | 0.23184 |
| `m7g.12xlarge.hourly_price` | 1.9584 |
| `m7g.16xlarge.hourly_price` | 2.6112 |
| `m7g.2xlarge.hourly_price` | 0.3264 |
| `m7g.4xlarge.hourly_price` | 0.6528 |
| `m7g.8xlarge.hourly_price` | 1.3056 |
| `m7g.large.hourly_price` | 0.0816 |
| `m7g.medium.hourly_price` | 0.0408 |
| `m7g.xlarge.hourly_price` | 0.1632 |
| `m7gd.12xlarge.hourly_price` | 2.5628 |
| `m7gd.16xlarge.hourly_price` | 3.4171 |
| `m7gd.2xlarge.hourly_price` | 0.4271 |
| `m7gd.4xlarge.hourly_price` | 0.8543 |
| `m7gd.8xlarge.hourly_price` | 1.7086 |
| `m7gd.large.hourly_price` | 0.1068 |
| `m7gd.medium.hourly_price` | 0.0534 |
| `m7gd.xlarge.hourly_price` | 0.2136 |
| `m7i-flex.12xlarge.hourly_price` | 2.29824 |
| `m7i-flex.16xlarge.hourly_price` | 3.06432 |
| `m7i-flex.2xlarge.hourly_price` | 0.38304 |
| `m7i-flex.4xlarge.hourly_price` | 0.76608 |
| `m7i-flex.8xlarge.hourly_price` | 1.53216 |
| `m7i-flex.large.hourly_price` | 0.09576 |
| `m7i-flex.xlarge.hourly_price` | 0.19152 |
| `m7i.12xlarge.hourly_price` | 2.4192 |
| `m7i.16xlarge.hourly_price` | 3.2256 |
| `m7i.24xlarge.hourly_price` | 4.8384 |
| `m7i.2xlarge.hourly_price` | 0.4032 |
| `m7i.48xlarge.hourly_price` | 9.6768 |
| `m7i.4xlarge.hourly_price` | 0.8064 |
| `m7i.8xlarge.hourly_price` | 1.6128 |
| `m7i.large.hourly_price` | 0.1008 |
| `m7i.xlarge.hourly_price` | 0.2016 |
| `m8a.12xlarge.hourly_price` | 2.92128 |
| `m8a.16xlarge.hourly_price` | 3.89504 |
| `m8a.24xlarge.hourly_price` | 5.84256 |
| `m8a.2xlarge.hourly_price` | 0.48688 |
| `m8a.48xlarge.hourly_price` | 11.6851 |
| `m8a.4xlarge.hourly_price` | 0.97376 |
| `m8a.8xlarge.hourly_price` | 1.94752 |
| `m8a.large.hourly_price` | 0.12172 |
| `m8a.medium.hourly_price` | 0.06086 |
| `m8a.xlarge.hourly_price` | 0.24344 |
| `m8azn.12xlarge.hourly_price` | 4.95504 |
| `m8azn.24xlarge.hourly_price` | 9.91008 |
| `m8azn.3xlarge.hourly_price` | 1.23876 |
| `m8azn.6xlarge.hourly_price` | 2.47752 |
| `m8azn.large.hourly_price` | 0.20646 |
| `m8azn.medium.hourly_price` | 0.10323 |
| `m8azn.xlarge.hourly_price` | 0.41292 |
| `m8g.12xlarge.hourly_price` | 2.15424 |
| `m8g.16xlarge.hourly_price` | 2.87232 |
| `m8g.24xlarge.hourly_price` | 4.30848 |
| `m8g.2xlarge.hourly_price` | 0.35904 |
| `m8g.48xlarge.hourly_price` | 8.61696 |
| `m8g.4xlarge.hourly_price` | 0.71808 |
| `m8g.8xlarge.hourly_price` | 1.43616 |
| `m8g.large.hourly_price` | 0.08976 |
| `m8g.medium.hourly_price` | 0.04488 |
| `m8g.xlarge.hourly_price` | 0.17952 |
| `m8gb.12xlarge.hourly_price` | 3.492 |
| `m8gb.16xlarge.hourly_price` | 4.656 |
| `m8gb.24xlarge.hourly_price` | 6.984 |
| `m8gb.2xlarge.hourly_price` | 0.582 |
| `m8gb.48xlarge.hourly_price` | 13.968 |
| `m8gb.4xlarge.hourly_price` | 1.164 |
| `m8gb.8xlarge.hourly_price` | 2.328 |
| `m8gb.large.hourly_price` | 0.1455 |
| `m8gb.medium.hourly_price` | 0.07275 |
| `m8gb.xlarge.hourly_price` | 0.291 |
| `m8gd.12xlarge.hourly_price` | 2.76768 |
| `m8gd.16xlarge.hourly_price` | 3.69024 |
| `m8gd.24xlarge.hourly_price` | 5.53536 |
| `m8gd.2xlarge.hourly_price` | 0.46128 |
| `m8gd.48xlarge.hourly_price` | 11.0707 |
| `m8gd.4xlarge.hourly_price` | 0.92256 |
| `m8gd.8xlarge.hourly_price` | 1.84512 |
| `m8gd.large.hourly_price` | 0.11532 |
| `m8gd.medium.hourly_price` | 0.05766 |
| `m8gd.xlarge.hourly_price` | 0.23064 |
| `m8gn.12xlarge.hourly_price` | 3.492 |
| `m8gn.16xlarge.hourly_price` | 4.656 |
| `m8gn.24xlarge.hourly_price` | 6.984 |
| `m8gn.2xlarge.hourly_price` | 0.582 |
| `m8gn.48xlarge.hourly_price` | 13.968 |
| `m8gn.4xlarge.hourly_price` | 1.164 |
| `m8gn.8xlarge.hourly_price` | 2.328 |
| `m8gn.large.hourly_price` | 0.1455 |
| `m8gn.medium.hourly_price` | 0.0728 |
| `m8gn.xlarge.hourly_price` | 0.291 |
| `m8i-flex.12xlarge.hourly_price` | 2.4132 |
| `m8i-flex.16xlarge.hourly_price` | 3.2176 |
| `m8i-flex.2xlarge.hourly_price` | 0.4022 |
| `m8i-flex.4xlarge.hourly_price` | 0.8044 |
| `m8i-flex.8xlarge.hourly_price` | 1.6088 |
| `m8i-flex.large.hourly_price` | 0.10055 |
| `m8i-flex.xlarge.hourly_price` | 0.2011 |
| `m8i.12xlarge.hourly_price` | 2.54016 |
| `m8i.16xlarge.hourly_price` | 3.38688 |
| `m8i.24xlarge.hourly_price` | 5.08032 |
| `m8i.2xlarge.hourly_price` | 0.42336 |
| `m8i.32xlarge.hourly_price` | 6.77376 |
| `m8i.48xlarge.hourly_price` | 10.1606 |
| `m8i.4xlarge.hourly_price` | 0.84672 |
| `m8i.8xlarge.hourly_price` | 1.69344 |
| `m8i.96xlarge.hourly_price` | 20.3213 |
| `m8i.large.hourly_price` | 0.10584 |
| `m8i.xlarge.hourly_price` | 0.21168 |
| `m8ib.12xlarge.hourly_price` | 4.00992 |
| `m8ib.16xlarge.hourly_price` | 5.34656 |
| `m8ib.24xlarge.hourly_price` | 8.01984 |
| `m8ib.2xlarge.hourly_price` | 0.66832 |
| `m8ib.32xlarge.hourly_price` | 10.6931 |
| `m8ib.48xlarge.hourly_price` | 16.0397 |
| `m8ib.4xlarge.hourly_price` | 1.33664 |
| `m8ib.8xlarge.hourly_price` | 2.67328 |
| `m8ib.96xlarge.hourly_price` | 32.0794 |
| `m8ib.large.hourly_price` | 0.16708 |
| `m8ib.xlarge.hourly_price` | 0.33416 |
| `m8id.12xlarge.hourly_price` | 3.13248 |
| `m8id.16xlarge.hourly_price` | 4.17664 |
| `m8id.24xlarge.hourly_price` | 6.26496 |
| `m8id.2xlarge.hourly_price` | 0.52208 |
| `m8id.32xlarge.hourly_price` | 8.35328 |
| `m8id.48xlarge.hourly_price` | 12.5299 |
| `m8id.4xlarge.hourly_price` | 1.04416 |
| `m8id.8xlarge.hourly_price` | 2.08832 |
| `m8id.96xlarge.hourly_price` | 25.0598 |
| `m8id.large.hourly_price` | 0.13052 |
| `m8id.xlarge.hourly_price` | 0.26104 |
| `m8idb.12xlarge.hourly_price` | 4.58256 |
| `m8idb.16xlarge.hourly_price` | 6.11008 |
| `m8idb.24xlarge.hourly_price` | 9.16512 |
| `m8idb.2xlarge.hourly_price` | 0.76376 |
| `m8idb.32xlarge.hourly_price` | 12.2202 |
| `m8idb.48xlarge.hourly_price` | 18.3302 |
| `m8idb.4xlarge.hourly_price` | 1.52752 |
| `m8idb.8xlarge.hourly_price` | 3.05504 |
| `m8idb.96xlarge.hourly_price` | 36.6605 |
| `m8idb.large.hourly_price` | 0.19094 |
| `m8idb.xlarge.hourly_price` | 0.38188 |
| `m8idn.12xlarge.hourly_price` | 4.58256 |
| `m8idn.16xlarge.hourly_price` | 6.11008 |
| `m8idn.24xlarge.hourly_price` | 9.16512 |
| `m8idn.2xlarge.hourly_price` | 0.76376 |
| `m8idn.32xlarge.hourly_price` | 12.2202 |
| `m8idn.48xlarge.hourly_price` | 18.3302 |
| `m8idn.4xlarge.hourly_price` | 1.52752 |
| `m8idn.8xlarge.hourly_price` | 3.05504 |
| `m8idn.96xlarge.hourly_price` | 36.6605 |
| `m8idn.large.hourly_price` | 0.19094 |
| `m8idn.xlarge.hourly_price` | 0.38188 |
| `m8in.12xlarge.hourly_price` | 4.00992 |
| `m8in.16xlarge.hourly_price` | 5.34656 |
| `m8in.24xlarge.hourly_price` | 8.01984 |
| `m8in.2xlarge.hourly_price` | 0.66832 |
| `m8in.32xlarge.hourly_price` | 10.6931 |
| `m8in.48xlarge.hourly_price` | 16.0397 |
| `m8in.4xlarge.hourly_price` | 1.33664 |
| `m8in.8xlarge.hourly_price` | 2.67328 |
| `m8in.96xlarge.hourly_price` | 32.0794 |
| `m8in.large.hourly_price` | 0.16708 |
| `m8in.xlarge.hourly_price` | 0.33416 |
| `m8ine.12xlarge.hourly_price` | 5.0124 |
| `m8ine.2xlarge.hourly_price` | 0.8354 |
| `m8ine.4xlarge.hourly_price` | 1.6708 |
| `m8ine.8xlarge.hourly_price` | 3.3416 |
| `m8ine.large.hourly_price` | 0.20885 |
| `m8ine.xlarge.hourly_price` | 0.4177 |
| `m9g.12xlarge.hourly_price` | 2.34816 |
| `m9g.16xlarge.hourly_price` | 3.13088 |
| `m9g.24xlarge.hourly_price` | 4.69632 |
| `m9g.2xlarge.hourly_price` | 0.39136 |
| `m9g.48xlarge.hourly_price` | 9.39264 |
| `m9g.4xlarge.hourly_price` | 0.78272 |
| `m9g.8xlarge.hourly_price` | 1.56544 |
| `m9g.large.hourly_price` | 0.09784 |
| `m9g.medium.hourly_price` | 0.04892 |
| `m9g.xlarge.hourly_price` | 0.19568 |
| `m9gd.12xlarge.hourly_price` | 3.0168 |
| `m9gd.16xlarge.hourly_price` | 4.0224 |
| `m9gd.24xlarge.hourly_price` | 6.0336 |
| `m9gd.2xlarge.hourly_price` | 0.5028 |
| `m9gd.48xlarge.hourly_price` | 12.0672 |
| `m9gd.4xlarge.hourly_price` | 1.0056 |
| `m9gd.8xlarge.hourly_price` | 2.0112 |
| `m9gd.large.hourly_price` | 0.1257 |
| `m9gd.medium.hourly_price` | 0.06285 |
| `m9gd.xlarge.hourly_price` | 0.2514 |
| `p2.16xlarge.hourly_price` | 14.4 |
| `p2.8xlarge.hourly_price` | 7.2 |
| `p2.xlarge.hourly_price` | 0.9 |
| `p3.16xlarge.hourly_price` | 24.48 |
| `p3.2xlarge.hourly_price` | 3.06 |
| `p3.8xlarge.hourly_price` | 12.24 |
| `p3dn.24xlarge.hourly_price` | 31.212 |
| `p4d.24xlarge.hourly_price` | 21.9576 |
| `p4de.24xlarge.hourly_price` | 27.4471 |
| `p5.48xlarge.hourly_price` | 55.04 |
| `p5.4xlarge.hourly_price` | 6.88 |
| `p5e.48xlarge.hourly_price` | 63.296 |
| `p5en.48xlarge.hourly_price` | 63.296 |
| `p6-b200.48xlarge.hourly_price` | 113.933 |
| `p6-b300.48xlarge.hourly_price` | 142.416 |
| `r3.2xlarge.hourly_price` | 0.665 |
| `r3.4xlarge.hourly_price` | 1.33 |
| `r3.8xlarge.hourly_price` | 2.66 |
| `r3.large.hourly_price` | 0.166 |
| `r3.xlarge.hourly_price` | 0.333 |
| `r4.16xlarge.hourly_price` | 4.256 |
| `r4.2xlarge.hourly_price` | 0.532 |
| `r4.4xlarge.hourly_price` | 1.064 |
| `r4.8xlarge.hourly_price` | 2.128 |
| `r4.large.hourly_price` | 0.133 |
| `r4.xlarge.hourly_price` | 0.266 |
| `r5.12xlarge.hourly_price` | 3.024 |
| `r5.16xlarge.hourly_price` | 4.032 |
| `r5.24xlarge.hourly_price` | 6.048 |
| `r5.2xlarge.hourly_price` | 0.504 |
| `r5.4xlarge.hourly_price` | 1.008 |
| `r5.8xlarge.hourly_price` | 2.016 |
| `r5.large.hourly_price` | 0.126 |
| `r5.xlarge.hourly_price` | 0.252 |
| `r5a.12xlarge.hourly_price` | 2.712 |
| `r5a.16xlarge.hourly_price` | 3.616 |
| `r5a.24xlarge.hourly_price` | 5.424 |
| `r5a.2xlarge.hourly_price` | 0.452 |
| `r5a.4xlarge.hourly_price` | 0.904 |
| `r5a.8xlarge.hourly_price` | 1.808 |
| `r5a.large.hourly_price` | 0.113 |
| `r5a.xlarge.hourly_price` | 0.226 |
| `r5ad.12xlarge.hourly_price` | 3.144 |
| `r5ad.16xlarge.hourly_price` | 4.192 |
| `r5ad.24xlarge.hourly_price` | 6.288 |
| `r5ad.2xlarge.hourly_price` | 0.524 |
| `r5ad.4xlarge.hourly_price` | 1.048 |
| `r5ad.8xlarge.hourly_price` | 2.096 |
| `r5ad.large.hourly_price` | 0.131 |
| `r5ad.xlarge.hourly_price` | 0.262 |
| `r5b.12xlarge.hourly_price` | 3.576 |
| `r5b.16xlarge.hourly_price` | 4.768 |
| `r5b.24xlarge.hourly_price` | 7.152 |
| `r5b.2xlarge.hourly_price` | 0.596 |
| `r5b.4xlarge.hourly_price` | 1.192 |
| `r5b.8xlarge.hourly_price` | 2.384 |
| `r5b.large.hourly_price` | 0.149 |
| `r5b.xlarge.hourly_price` | 0.298 |
| `r5d.12xlarge.hourly_price` | 3.456 |
| `r5d.16xlarge.hourly_price` | 4.608 |
| `r5d.24xlarge.hourly_price` | 6.912 |
| `r5d.2xlarge.hourly_price` | 0.576 |
| `r5d.4xlarge.hourly_price` | 1.152 |
| `r5d.8xlarge.hourly_price` | 2.304 |
| `r5d.large.hourly_price` | 0.144 |
| `r5d.xlarge.hourly_price` | 0.288 |
| `r5dn.12xlarge.hourly_price` | 4.008 |
| `r5dn.16xlarge.hourly_price` | 5.344 |
| `r5dn.24xlarge.hourly_price` | 8.016 |
| `r5dn.2xlarge.hourly_price` | 0.668 |
| `r5dn.4xlarge.hourly_price` | 1.336 |
| `r5dn.8xlarge.hourly_price` | 2.672 |
| `r5dn.large.hourly_price` | 0.167 |
| `r5dn.xlarge.hourly_price` | 0.334 |
| `r5n.12xlarge.hourly_price` | 3.576 |
| `r5n.16xlarge.hourly_price` | 4.768 |
| `r5n.24xlarge.hourly_price` | 7.152 |
| `r5n.2xlarge.hourly_price` | 0.596 |
| `r5n.4xlarge.hourly_price` | 1.192 |
| `r5n.8xlarge.hourly_price` | 2.384 |
| `r5n.large.hourly_price` | 0.149 |
| `r5n.xlarge.hourly_price` | 0.298 |
| `r6a.12xlarge.hourly_price` | 2.7216 |
| `r6a.16xlarge.hourly_price` | 3.6288 |
| `r6a.24xlarge.hourly_price` | 5.4432 |
| `r6a.2xlarge.hourly_price` | 0.4536 |
| `r6a.32xlarge.hourly_price` | 7.2576 |
| `r6a.48xlarge.hourly_price` | 10.8864 |
| `r6a.4xlarge.hourly_price` | 0.9072 |
| `r6a.8xlarge.hourly_price` | 1.8144 |
| `r6a.large.hourly_price` | 0.1134 |
| `r6a.xlarge.hourly_price` | 0.2268 |
| `r6g.12xlarge.hourly_price` | 2.4192 |
| `r6g.16xlarge.hourly_price` | 3.2256 |
| `r6g.2xlarge.hourly_price` | 0.4032 |
| `r6g.4xlarge.hourly_price` | 0.8064 |
| `r6g.8xlarge.hourly_price` | 1.6128 |
| `r6g.large.hourly_price` | 0.1008 |
| `r6g.medium.hourly_price` | 0.0504 |
| `r6g.xlarge.hourly_price` | 0.2016 |
| `r6gd.12xlarge.hourly_price` | 2.7648 |
| `r6gd.16xlarge.hourly_price` | 3.6864 |
| `r6gd.2xlarge.hourly_price` | 0.4608 |
| `r6gd.4xlarge.hourly_price` | 0.9216 |
| `r6gd.8xlarge.hourly_price` | 1.8432 |
| `r6gd.large.hourly_price` | 0.1152 |
| `r6gd.medium.hourly_price` | 0.0576 |
| `r6gd.xlarge.hourly_price` | 0.2304 |
| `r6i.12xlarge.hourly_price` | 3.024 |
| `r6i.16xlarge.hourly_price` | 4.032 |
| `r6i.24xlarge.hourly_price` | 6.048 |
| `r6i.2xlarge.hourly_price` | 0.504 |
| `r6i.32xlarge.hourly_price` | 8.064 |
| `r6i.4xlarge.hourly_price` | 1.008 |
| `r6i.8xlarge.hourly_price` | 2.016 |
| `r6i.large.hourly_price` | 0.126 |
| `r6i.xlarge.hourly_price` | 0.252 |
| `r6id.12xlarge.hourly_price` | 3.6288 |
| `r6id.16xlarge.hourly_price` | 4.8384 |
| `r6id.24xlarge.hourly_price` | 7.2576 |
| `r6id.2xlarge.hourly_price` | 0.6048 |
| `r6id.32xlarge.hourly_price` | 9.6768 |
| `r6id.4xlarge.hourly_price` | 1.2096 |
| `r6id.8xlarge.hourly_price` | 2.4192 |
| `r6id.large.hourly_price` | 0.1512 |
| `r6id.xlarge.hourly_price` | 0.3024 |
| `r6idn.12xlarge.hourly_price` | 4.68936 |
| `r6idn.16xlarge.hourly_price` | 6.25248 |
| `r6idn.24xlarge.hourly_price` | 9.37872 |
| `r6idn.2xlarge.hourly_price` | 0.78156 |
| `r6idn.32xlarge.hourly_price` | 12.505 |
| `r6idn.4xlarge.hourly_price` | 1.56312 |
| `r6idn.8xlarge.hourly_price` | 3.12624 |
| `r6idn.large.hourly_price` | 0.19539 |
| `r6idn.xlarge.hourly_price` | 0.39078 |
| `r6in.12xlarge.hourly_price` | 4.18392 |
| `r6in.16xlarge.hourly_price` | 5.57856 |
| `r6in.24xlarge.hourly_price` | 8.36784 |
| `r6in.2xlarge.hourly_price` | 0.69732 |
| `r6in.32xlarge.hourly_price` | 11.1571 |
| `r6in.4xlarge.hourly_price` | 1.39464 |
| `r6in.8xlarge.hourly_price` | 2.78928 |
| `r6in.large.hourly_price` | 0.17433 |
| `r6in.xlarge.hourly_price` | 0.34866 |
| `r7a.12xlarge.hourly_price` | 3.6516 |
| `r7a.16xlarge.hourly_price` | 4.8688 |
| `r7a.24xlarge.hourly_price` | 7.3032 |
| `r7a.2xlarge.hourly_price` | 0.6086 |
| `r7a.32xlarge.hourly_price` | 9.7376 |
| `r7a.48xlarge.hourly_price` | 14.6064 |
| `r7a.4xlarge.hourly_price` | 1.2172 |
| `r7a.8xlarge.hourly_price` | 2.4344 |
| `r7a.large.hourly_price` | 0.15215 |
| `r7a.medium.hourly_price` | 0.07608 |
| `r7a.xlarge.hourly_price` | 0.3043 |
| `r7g.12xlarge.hourly_price` | 2.5704 |
| `r7g.16xlarge.hourly_price` | 3.4272 |
| `r7g.2xlarge.hourly_price` | 0.4284 |
| `r7g.4xlarge.hourly_price` | 0.8568 |
| `r7g.8xlarge.hourly_price` | 1.7136 |
| `r7g.large.hourly_price` | 0.1071 |
| `r7g.medium.hourly_price` | 0.0536 |
| `r7g.xlarge.hourly_price` | 0.2142 |
| `r7gd.12xlarge.hourly_price` | 3.2659 |
| `r7gd.16xlarge.hourly_price` | 4.3546 |
| `r7gd.2xlarge.hourly_price` | 0.5443 |
| `r7gd.4xlarge.hourly_price` | 1.0886 |
| `r7gd.8xlarge.hourly_price` | 2.1773 |
| `r7gd.large.hourly_price` | 0.1361 |
| `r7gd.medium.hourly_price` | 0.068 |
| `r7gd.xlarge.hourly_price` | 0.2722 |
| `r7i.12xlarge.hourly_price` | 3.1752 |
| `r7i.16xlarge.hourly_price` | 4.2336 |
| `r7i.24xlarge.hourly_price` | 6.3504 |
| `r7i.2xlarge.hourly_price` | 0.5292 |
| `r7i.48xlarge.hourly_price` | 12.7008 |
| `r7i.4xlarge.hourly_price` | 1.0584 |
| `r7i.8xlarge.hourly_price` | 2.1168 |
| `r7i.large.hourly_price` | 0.1323 |
| `r7i.xlarge.hourly_price` | 0.2646 |
| `r7iz.12xlarge.hourly_price` | 4.464 |
| `r7iz.16xlarge.hourly_price` | 5.952 |
| `r7iz.2xlarge.hourly_price` | 0.744 |
| `r7iz.32xlarge.hourly_price` | 11.904 |
| `r7iz.4xlarge.hourly_price` | 1.488 |
| `r7iz.8xlarge.hourly_price` | 2.976 |
| `r7iz.large.hourly_price` | 0.186 |
| `r7iz.xlarge.hourly_price` | 0.372 |
| `r8a.12xlarge.hourly_price` | 3.83424 |
| `r8a.16xlarge.hourly_price` | 5.11232 |
| `r8a.24xlarge.hourly_price` | 7.66848 |
| `r8a.2xlarge.hourly_price` | 0.63904 |
| `r8a.48xlarge.hourly_price` | 15.337 |
| `r8a.4xlarge.hourly_price` | 1.27808 |
| `r8a.8xlarge.hourly_price` | 2.55616 |
| `r8a.large.hourly_price` | 0.15976 |
| `r8a.medium.hourly_price` | 0.07988 |
| `r8a.xlarge.hourly_price` | 0.31952 |
| `r8g.12xlarge.hourly_price` | 2.82768 |
| `r8g.16xlarge.hourly_price` | 3.77024 |
| `r8g.24xlarge.hourly_price` | 5.65536 |
| `r8g.2xlarge.hourly_price` | 0.47128 |
| `r8g.48xlarge.hourly_price` | 11.3107 |
| `r8g.4xlarge.hourly_price` | 0.94256 |
| `r8g.8xlarge.hourly_price` | 1.88512 |
| `r8g.large.hourly_price` | 0.11782 |
| `r8g.medium.hourly_price` | 0.05891 |
| `r8g.xlarge.hourly_price` | 0.23564 |
| `r8gb.12xlarge.hourly_price` | 4.37232 |
| `r8gb.16xlarge.hourly_price` | 5.82976 |
| `r8gb.24xlarge.hourly_price` | 8.74464 |
| `r8gb.2xlarge.hourly_price` | 0.72872 |
| `r8gb.48xlarge.hourly_price` | 17.4893 |
| `r8gb.4xlarge.hourly_price` | 1.45744 |
| `r8gb.8xlarge.hourly_price` | 2.91488 |
| `r8gb.large.hourly_price` | 0.18218 |
| `r8gb.medium.hourly_price` | 0.09109 |
| `r8gb.xlarge.hourly_price` | 0.36436 |
| `r8gd.12xlarge.hourly_price` | 3.52704 |
| `r8gd.16xlarge.hourly_price` | 4.70272 |
| `r8gd.24xlarge.hourly_price` | 7.05408 |
| `r8gd.2xlarge.hourly_price` | 0.58784 |
| `r8gd.48xlarge.hourly_price` | 14.1082 |
| `r8gd.4xlarge.hourly_price` | 1.17568 |
| `r8gd.8xlarge.hourly_price` | 2.35136 |
| `r8gd.large.hourly_price` | 0.14696 |
| `r8gd.medium.hourly_price` | 0.07348 |
| `r8gd.xlarge.hourly_price` | 0.29392 |
| `r8gn.12xlarge.hourly_price` | 4.3723 |
| `r8gn.16xlarge.hourly_price` | 5.8298 |
| `r8gn.24xlarge.hourly_price` | 8.7446 |
| `r8gn.2xlarge.hourly_price` | 0.7287 |
| `r8gn.48xlarge.hourly_price` | 17.4893 |
| `r8gn.4xlarge.hourly_price` | 1.4574 |
| `r8gn.8xlarge.hourly_price` | 2.9149 |
| `r8gn.large.hourly_price` | 0.1822 |
| `r8gn.medium.hourly_price` | 0.0911 |
| `r8gn.xlarge.hourly_price` | 0.3644 |
| `r8i-flex.12xlarge.hourly_price` | 3.16728 |
| `r8i-flex.16xlarge.hourly_price` | 4.22304 |
| `r8i-flex.2xlarge.hourly_price` | 0.52788 |
| `r8i-flex.4xlarge.hourly_price` | 1.05576 |
| `r8i-flex.8xlarge.hourly_price` | 2.11152 |
| `r8i-flex.large.hourly_price` | 0.13197 |
| `r8i-flex.xlarge.hourly_price` | 0.26394 |
| `r8i.12xlarge.hourly_price` | 3.33408 |
| `r8i.16xlarge.hourly_price` | 4.44544 |
| `r8i.24xlarge.hourly_price` | 6.66816 |
| `r8i.2xlarge.hourly_price` | 0.55568 |
| `r8i.32xlarge.hourly_price` | 8.89088 |
| `r8i.48xlarge.hourly_price` | 13.3363 |
| `r8i.4xlarge.hourly_price` | 1.11136 |
| `r8i.8xlarge.hourly_price` | 2.22272 |
| `r8i.96xlarge.hourly_price` | 26.6726 |
| `r8i.large.hourly_price` | 0.13892 |
| `r8i.xlarge.hourly_price` | 0.27784 |
| `r8ib.12xlarge.hourly_price` | 5.0208 |
| `r8ib.16xlarge.hourly_price` | 6.6944 |
| `r8ib.24xlarge.hourly_price` | 10.0416 |
| `r8ib.2xlarge.hourly_price` | 0.8368 |
| `r8ib.32xlarge.hourly_price` | 13.3888 |
| `r8ib.48xlarge.hourly_price` | 20.0832 |
| `r8ib.4xlarge.hourly_price` | 1.6736 |
| `r8ib.8xlarge.hourly_price` | 3.3472 |
| `r8ib.96xlarge.hourly_price` | 40.1664 |
| `r8ib.large.hourly_price` | 0.2092 |
| `r8ib.xlarge.hourly_price` | 0.4184 |
| `r8id.12xlarge.hourly_price` | 3.99168 |
| `r8id.16xlarge.hourly_price` | 5.32224 |
| `r8id.24xlarge.hourly_price` | 7.98336 |
| `r8id.2xlarge.hourly_price` | 0.66528 |
| `r8id.32xlarge.hourly_price` | 10.6445 |
| `r8id.48xlarge.hourly_price` | 15.9667 |
| `r8id.4xlarge.hourly_price` | 1.33056 |
| `r8id.8xlarge.hourly_price` | 2.66112 |
| `r8id.96xlarge.hourly_price` | 31.9334 |
| `r8id.large.hourly_price` | 0.16632 |
| `r8id.xlarge.hourly_price` | 0.33264 |
| `r8idb.12xlarge.hourly_price` | 5.62728 |
| `r8idb.16xlarge.hourly_price` | 7.50304 |
| `r8idb.24xlarge.hourly_price` | 11.2546 |
| `r8idb.2xlarge.hourly_price` | 0.93788 |
| `r8idb.32xlarge.hourly_price` | 15.0061 |
| `r8idb.48xlarge.hourly_price` | 22.5091 |
| `r8idb.4xlarge.hourly_price` | 1.87576 |
| `r8idb.8xlarge.hourly_price` | 3.75152 |
| `r8idb.96xlarge.hourly_price` | 45.0182 |
| `r8idb.large.hourly_price` | 0.23447 |
| `r8idb.xlarge.hourly_price` | 0.46894 |
| `r8idn.12xlarge.hourly_price` | 5.62728 |
| `r8idn.16xlarge.hourly_price` | 7.50304 |
| `r8idn.24xlarge.hourly_price` | 11.2546 |
| `r8idn.2xlarge.hourly_price` | 0.93788 |
| `r8idn.32xlarge.hourly_price` | 15.0061 |
| `r8idn.48xlarge.hourly_price` | 22.5091 |
| `r8idn.4xlarge.hourly_price` | 1.87576 |
| `r8idn.8xlarge.hourly_price` | 3.75152 |
| `r8idn.96xlarge.hourly_price` | 45.0182 |
| `r8idn.large.hourly_price` | 0.23447 |
| `r8idn.xlarge.hourly_price` | 0.46894 |
| `r8in.12xlarge.hourly_price` | 5.0208 |
| `r8in.16xlarge.hourly_price` | 6.6944 |
| `r8in.24xlarge.hourly_price` | 10.0416 |
| `r8in.2xlarge.hourly_price` | 0.8368 |
| `r8in.32xlarge.hourly_price` | 13.3888 |
| `r8in.48xlarge.hourly_price` | 20.0832 |
| `r8in.4xlarge.hourly_price` | 1.6736 |
| `r8in.8xlarge.hourly_price` | 3.3472 |
| `r8in.96xlarge.hourly_price` | 40.1664 |
| `r8in.large.hourly_price` | 0.2092 |
| `r8in.xlarge.hourly_price` | 0.4184 |
| `r9g.12xlarge.hourly_price` | 3.08208 |
| `r9g.16xlarge.hourly_price` | 4.10944 |
| `r9g.24xlarge.hourly_price` | 6.16416 |
| `r9g.2xlarge.hourly_price` | 0.51368 |
| `r9g.48xlarge.hourly_price` | 12.3283 |
| `r9g.4xlarge.hourly_price` | 1.02736 |
| `r9g.8xlarge.hourly_price` | 2.05472 |
| `r9g.large.hourly_price` | 0.12842 |
| `r9g.medium.hourly_price` | 0.06421 |
| `r9g.xlarge.hourly_price` | 0.25684 |
| `r9gd.12xlarge.hourly_price` | 3.84432 |
| `r9gd.16xlarge.hourly_price` | 5.12576 |
| `r9gd.24xlarge.hourly_price` | 7.68864 |
| `r9gd.2xlarge.hourly_price` | 0.64072 |
| `r9gd.48xlarge.hourly_price` | 15.3773 |
| `r9gd.4xlarge.hourly_price` | 1.28144 |
| `r9gd.8xlarge.hourly_price` | 2.56288 |
| `r9gd.large.hourly_price` | 0.16018 |
| `r9gd.medium.hourly_price` | 0.08009 |
| `r9gd.xlarge.hourly_price` | 0.32036 |
| `t1.micro.hourly_price` | 0.02 |
| `t2.2xlarge.hourly_price` | 0.3712 |
| `t2.large.hourly_price` | 0.0928 |
| `t2.medium.hourly_price` | 0.0464 |
| `t2.micro.hourly_price` | 0.0116 |
| `t2.nano.hourly_price` | 0.0058 |
| `t2.small.hourly_price` | 0.023 |
| `t2.xlarge.hourly_price` | 0.1856 |
| `t3.2xlarge.hourly_price` | 0.3328 |
| `t3.large.hourly_price` | 0.0832 |
| `t3.medium.hourly_price` | 0.0416 |
| `t3.micro.hourly_price` | 0.0104 |
| `t3.nano.hourly_price` | 0.0052 |
| `t3.small.hourly_price` | 0.0208 |
| `t3.xlarge.hourly_price` | 0.1664 |
| `t3a.2xlarge.hourly_price` | 0.3008 |
| `t3a.large.hourly_price` | 0.0752 |
| `t3a.medium.hourly_price` | 0.0376 |
| `t3a.micro.hourly_price` | 0.0094 |
| `t3a.nano.hourly_price` | 0.0047 |
| `t3a.small.hourly_price` | 0.0188 |
| `t3a.xlarge.hourly_price` | 0.1504 |
| `t4g.2xlarge.hourly_price` | 0.2688 |
| `t4g.large.hourly_price` | 0.0672 |
| `t4g.medium.hourly_price` | 0.0336 |
| `t4g.micro.hourly_price` | 0.0084 |
| `t4g.nano.hourly_price` | 0.0042 |
| `t4g.small.hourly_price` | 0.0168 |
| `t4g.xlarge.hourly_price` | 0.1344 |
| `t8i.medium.hourly_price` | 0.04992 |
| `t8i.micro.hourly_price` | 0.01248 |
| `t8i.nano.hourly_price` | 0.00624 |
| `t8i.small.hourly_price` | 0.02496 |
| `t9g.medium.hourly_price` | 0.04166 |
| `t9g.micro.hourly_price` | 0.01042 |
| `t9g.nano.hourly_price` | 0.00521 |
| `t9g.small.hourly_price` | 0.02083 |
| `trn1.2xlarge.hourly_price` | 1.34375 |
| `trn1.32xlarge.hourly_price` | 21.5 |
| `trn1n.32xlarge.hourly_price` | 24.78 |
| `u-12tb1.112xlarge.hourly_price` | 109.2 |
| `u-18tb1.112xlarge.hourly_price` | 163.8 |
| `u-24tb1.112xlarge.hourly_price` | 218.4 |
| `u-3tb1.56xlarge.hourly_price` | 27.3 |
| `u-6tb1.112xlarge.hourly_price` | 54.6 |
| `u-6tb1.56xlarge.hourly_price` | 46.4039 |
| `u-9tb1.112xlarge.hourly_price` | 81.9 |
| `u7i-12tb.224xlarge.hourly_price` | 125.582 |
| `u7i-6tb.112xlarge.hourly_price` | 62.79 |
| `u7i-8tb.112xlarge.hourly_price` | 83.72 |
| `u7in-16tb.224xlarge.hourly_price` | 180.476 |
| `u7in-24tb.224xlarge.hourly_price` | 270.731 |
| `u7in-32tb.224xlarge.hourly_price` | 360.987 |
| `vt1.24xlarge.hourly_price` | 5.2 |
| `vt1.3xlarge.hourly_price` | 0.65 |
| `vt1.6xlarge.hourly_price` | 1.3 |
| `x1.16xlarge.hourly_price` | 6.669 |
| `x1.32xlarge.hourly_price` | 13.338 |
| `x1e.16xlarge.hourly_price` | 13.344 |
| `x1e.2xlarge.hourly_price` | 1.668 |
| `x1e.32xlarge.hourly_price` | 26.688 |
| `x1e.4xlarge.hourly_price` | 3.336 |
| `x1e.8xlarge.hourly_price` | 6.672 |
| `x1e.xlarge.hourly_price` | 0.834 |
| `x2gd.12xlarge.hourly_price` | 4.008 |
| `x2gd.16xlarge.hourly_price` | 5.344 |
| `x2gd.2xlarge.hourly_price` | 0.668 |
| `x2gd.4xlarge.hourly_price` | 1.336 |
| `x2gd.8xlarge.hourly_price` | 2.672 |
| `x2gd.large.hourly_price` | 0.167 |
| `x2gd.medium.hourly_price` | 0.0835 |
| `x2gd.xlarge.hourly_price` | 0.334 |
| `x2idn.16xlarge.hourly_price` | 6.669 |
| `x2idn.24xlarge.hourly_price` | 10.0035 |
| `x2idn.32xlarge.hourly_price` | 13.338 |
| `x2iedn.16xlarge.hourly_price` | 13.338 |
| `x2iedn.24xlarge.hourly_price` | 20.007 |
| `x2iedn.2xlarge.hourly_price` | 1.66725 |
| `x2iedn.32xlarge.hourly_price` | 26.676 |
| `x2iedn.4xlarge.hourly_price` | 3.3345 |
| `x2iedn.8xlarge.hourly_price` | 6.669 |
| `x2iedn.xlarge.hourly_price` | 0.83363 |
| `x2iezn.12xlarge.hourly_price` | 10.008 |
| `x2iezn.2xlarge.hourly_price` | 1.668 |
| `x2iezn.4xlarge.hourly_price` | 3.336 |
| `x2iezn.6xlarge.hourly_price` | 5.004 |
| `x2iezn.8xlarge.hourly_price` | 6.672 |
| `x8g.12xlarge.hourly_price` | 4.6896 |
| `x8g.16xlarge.hourly_price` | 6.2528 |
| `x8g.24xlarge.hourly_price` | 9.3792 |
| `x8g.2xlarge.hourly_price` | 0.7816 |
| `x8g.48xlarge.hourly_price` | 18.7584 |
| `x8g.4xlarge.hourly_price` | 1.5632 |
| `x8g.8xlarge.hourly_price` | 3.1264 |
| `x8g.large.hourly_price` | 0.1954 |
| `x8g.medium.hourly_price` | 0.0977 |
| `x8g.xlarge.hourly_price` | 0.3908 |
| `x8i.12xlarge.hourly_price` | 5.25192 |
| `x8i.16xlarge.hourly_price` | 7.00256 |
| `x8i.24xlarge.hourly_price` | 10.5038 |
| `x8i.2xlarge.hourly_price` | 0.87532 |
| `x8i.32xlarge.hourly_price` | 14.0051 |
| `x8i.48xlarge.hourly_price` | 21.0077 |
| `x8i.4xlarge.hourly_price` | 1.75064 |
| `x8i.64xlarge.hourly_price` | 28.0102 |
| `x8i.8xlarge.hourly_price` | 3.50128 |
| `x8i.96xlarge.hourly_price` | 48.7444 |
| `x8i.large.hourly_price` | 0.21883 |
| `x8i.xlarge.hourly_price` | 0.43766 |
| `x9g.12xlarge.hourly_price` | 5.86176 |
| `x9g.24xlarge.hourly_price` | 11.7235 |
| `x9g.2xlarge.hourly_price` | 0.97696 |
| `x9g.48xlarge.hourly_price` | 23.447 |
| `x9g.4xlarge.hourly_price` | 1.95392 |
| `x9g.large.hourly_price` | 0.24424 |
| `x9g.medium.hourly_price` | 0.12212 |
| `x9g.xlarge.hourly_price` | 0.48848 |
| `x9gd.12xlarge.hourly_price` | 6.74112 |
| `x9gd.24xlarge.hourly_price` | 13.4822 |
| `x9gd.2xlarge.hourly_price` | 1.12352 |
| `x9gd.48xlarge.hourly_price` | 26.9645 |
| `x9gd.4xlarge.hourly_price` | 2.24704 |
| `x9gd.large.hourly_price` | 0.28088 |
| `x9gd.medium.hourly_price` | 0.14044 |
| `x9gd.xlarge.hourly_price` | 0.56176 |
| `z1d.12xlarge.hourly_price` | 4.464 |
| `z1d.2xlarge.hourly_price` | 0.744 |
| `z1d.3xlarge.hourly_price` | 1.116 |
| `z1d.6xlarge.hourly_price` | 2.232 |
| `z1d.large.hourly_price` | 0.186 |
| `z1d.xlarge.hourly_price` | 0.372 |

### `ecs`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `fargate.cpu_per_vcpu_hour` | 0.04048 |
| `fargate.memory_per_gb_hour` | 0.004445 |

### `eks`

36 regions; 1 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `cluster.hourly_price` | 0.1 |

### `elasticache`

36 regions; 161 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `memcached.cache.c7gn.12xlarge.hourly_price` | 6.11 |
| `memcached.cache.c7gn.16xlarge.hourly_price` | 8.147 |
| `memcached.cache.c7gn.2xlarge.hourly_price` | 1.018 |
| `memcached.cache.c7gn.4xlarge.hourly_price` | 2.037 |
| `memcached.cache.c7gn.8xlarge.hourly_price` | 4.073 |
| `memcached.cache.c7gn.large.hourly_price` | 0.255 |
| `memcached.cache.c7gn.xlarge.hourly_price` | 0.509 |
| `memcached.cache.c8gn.12xlarge.hourly_price` | 5.5104 |
| `memcached.cache.c8gn.16xlarge.hourly_price` | 7.3472 |
| `memcached.cache.c8gn.2xlarge.hourly_price` | 0.9184 |
| `memcached.cache.c8gn.4xlarge.hourly_price` | 1.8368 |
| `memcached.cache.c8gn.8xlarge.hourly_price` | 3.6736 |
| `memcached.cache.c8gn.large.hourly_price` | 0.2296 |
| `memcached.cache.c8gn.xlarge.hourly_price` | 0.4592 |
| `memcached.cache.m4.10xlarge.hourly_price` | 3.112 |
| `memcached.cache.m4.2xlarge.hourly_price` | 0.623 |
| `memcached.cache.m4.4xlarge.hourly_price` | 1.245 |
| `memcached.cache.m4.large.hourly_price` | 0.156 |
| `memcached.cache.m4.xlarge.hourly_price` | 0.311 |
| `memcached.cache.m5.12xlarge.hourly_price` | 3.744 |
| `memcached.cache.m5.24xlarge.hourly_price` | 7.488 |
| `memcached.cache.m5.2xlarge.hourly_price` | 0.623 |
| `memcached.cache.m5.4xlarge.hourly_price` | 1.245 |
| `memcached.cache.m5.large.hourly_price` | 0.156 |
| `memcached.cache.m5.xlarge.hourly_price` | 0.311 |
| `memcached.cache.m6g.12xlarge.hourly_price` | 3.557 |
| `memcached.cache.m6g.16xlarge.hourly_price` | 4.743 |
| `memcached.cache.m6g.2xlarge.hourly_price` | 0.593 |
| `memcached.cache.m6g.4xlarge.hourly_price` | 1.186 |
| `memcached.cache.m6g.8xlarge.hourly_price` | 2.372 |
| `memcached.cache.m6g.large.hourly_price` | 0.149 |
| `memcached.cache.m6g.xlarge.hourly_price` | 0.297 |
| `memcached.cache.m7g.12xlarge.hourly_price` | 3.77 |
| `memcached.cache.m7g.16xlarge.hourly_price` | 5.028 |
| `memcached.cache.m7g.2xlarge.hourly_price` | 0.629 |
| `memcached.cache.m7g.4xlarge.hourly_price` | 1.257 |
| `memcached.cache.m7g.8xlarge.hourly_price` | 2.514 |
| `memcached.cache.m7g.large.hourly_price` | 0.158 |
| `memcached.cache.m7g.xlarge.hourly_price` | 0.315 |
| `memcached.cache.m8g.12xlarge.hourly_price` | 3.7969 |
| `memcached.cache.m8g.16xlarge.hourly_price` | 5.0625 |
| `memcached.cache.m8g.2xlarge.hourly_price` | 0.6328 |
| `memcached.cache.m8g.4xlarge.hourly_price` | 1.2656 |
| `memcached.cache.m8g.8xlarge.hourly_price` | 2.5313 |
| `memcached.cache.m8g.large.hourly_price` | 0.1582 |
| `memcached.cache.m8g.xlarge.hourly_price` | 0.3164 |
| `memcached.cache.r4.16xlarge.hourly_price` | 7.28 |
| `memcached.cache.r4.2xlarge.hourly_price` | 0.91 |
| `memcached.cache.r4.4xlarge.hourly_price` | 1.82 |
| `memcached.cache.r4.8xlarge.hourly_price` | 3.64 |
| `memcached.cache.r4.large.hourly_price` | 0.228 |
| `memcached.cache.r4.xlarge.hourly_price` | 0.455 |
| `memcached.cache.r5.12xlarge.hourly_price` | 5.184 |
| `memcached.cache.r5.24xlarge.hourly_price` | 10.368 |
| `memcached.cache.r5.2xlarge.hourly_price` | 0.862 |
| `memcached.cache.r5.4xlarge.hourly_price` | 1.724 |
| `memcached.cache.r5.large.hourly_price` | 0.216 |
| `memcached.cache.r5.xlarge.hourly_price` | 0.431 |
| `memcached.cache.r6g.12xlarge.hourly_price` | 4.925 |
| `memcached.cache.r6g.16xlarge.hourly_price` | 6.567 |
| `memcached.cache.r6g.2xlarge.hourly_price` | 0.821 |
| `memcached.cache.r6g.4xlarge.hourly_price` | 1.642 |
| `memcached.cache.r6g.8xlarge.hourly_price` | 3.284 |
| `memcached.cache.r6g.large.hourly_price` | 0.206 |
| `memcached.cache.r6g.xlarge.hourly_price` | 0.411 |
| `memcached.cache.r7g.12xlarge.hourly_price` | 5.235 |
| `memcached.cache.r7g.16xlarge.hourly_price` | 6.981 |
| `memcached.cache.r7g.2xlarge.hourly_price` | 0.873 |
| `memcached.cache.r7g.4xlarge.hourly_price` | 1.745 |
| `memcached.cache.r7g.8xlarge.hourly_price` | 3.491 |
| `memcached.cache.r7g.large.hourly_price` | 0.219 |
| `memcached.cache.r7g.xlarge.hourly_price` | 0.437 |
| `memcached.cache.r8g.12xlarge.hourly_price` | 5.2666 |
| `memcached.cache.r8g.16xlarge.hourly_price` | 7.0221 |
| `memcached.cache.r8g.2xlarge.hourly_price` | 0.8777 |
| `memcached.cache.r8g.4xlarge.hourly_price` | 1.7555 |
| `memcached.cache.r8g.8xlarge.hourly_price` | 3.511 |
| `memcached.cache.r8g.large.hourly_price` | 0.2195 |
| `memcached.cache.r8g.xlarge.hourly_price` | 0.4389 |
| `memcached.cache.t2.medium.hourly_price` | 0.068 |
| `memcached.cache.t2.micro.hourly_price` | 0.017 |
| `memcached.cache.t2.small.hourly_price` | 0.034 |
| `memcached.cache.t3.medium.hourly_price` | 0.068 |
| `memcached.cache.t3.micro.hourly_price` | 0.017 |
| `memcached.cache.t3.small.hourly_price` | 0.034 |
| `memcached.cache.t4g.medium.hourly_price` | 0.065 |
| `memcached.cache.t4g.micro.hourly_price` | 0.016 |
| `memcached.cache.t4g.small.hourly_price` | 0.032 |
| `redis.cache.c7gn.12xlarge.hourly_price` | 6.11 |
| `redis.cache.c7gn.16xlarge.hourly_price` | 8.147 |
| `redis.cache.c7gn.2xlarge.hourly_price` | 1.018 |
| `redis.cache.c7gn.4xlarge.hourly_price` | 2.037 |
| `redis.cache.c7gn.8xlarge.hourly_price` | 4.073 |
| `redis.cache.c7gn.large.hourly_price` | 0.255 |
| `redis.cache.c7gn.xlarge.hourly_price` | 0.509 |
| `redis.cache.m4.10xlarge.hourly_price` | 3.112 |
| `redis.cache.m4.2xlarge.hourly_price` | 0.623 |
| `redis.cache.m4.4xlarge.hourly_price` | 1.245 |
| `redis.cache.m4.large.hourly_price` | 0.156 |
| `redis.cache.m4.xlarge.hourly_price` | 0.311 |
| `redis.cache.m5.12xlarge.hourly_price` | 3.744 |
| `redis.cache.m5.24xlarge.hourly_price` | 7.488 |
| `redis.cache.m5.2xlarge.hourly_price` | 0.623 |
| `redis.cache.m5.4xlarge.hourly_price` | 1.245 |
| `redis.cache.m5.large.hourly_price` | 0.156 |
| `redis.cache.m5.xlarge.hourly_price` | 0.311 |
| `redis.cache.m6g.12xlarge.hourly_price` | 3.557 |
| `redis.cache.m6g.16xlarge.hourly_price` | 4.743 |
| `redis.cache.m6g.2xlarge.hourly_price` | 0.593 |
| `redis.cache.m6g.4xlarge.hourly_price` | 1.186 |
| `redis.cache.m6g.8xlarge.hourly_price` | 2.372 |
| `redis.cache.m6g.large.hourly_price` | 0.149 |
| `redis.cache.m6g.xlarge.hourly_price` | 0.297 |
| `redis.cache.m7g.12xlarge.hourly_price` | 3.77 |
| `redis.cache.m7g.16xlarge.hourly_price` | 5.028 |
| `redis.cache.m7g.2xlarge.hourly_price` | 0.629 |
| `redis.cache.m7g.4xlarge.hourly_price` | 1.257 |
| `redis.cache.m7g.8xlarge.hourly_price` | 2.514 |
| `redis.cache.m7g.large.hourly_price` | 0.158 |
| `redis.cache.m7g.xlarge.hourly_price` | 0.315 |
| `redis.cache.r4.16xlarge.hourly_price` | 7.28 |
| `redis.cache.r4.2xlarge.hourly_price` | 0.91 |
| `redis.cache.r4.4xlarge.hourly_price` | 1.82 |
| `redis.cache.r4.8xlarge.hourly_price` | 3.64 |
| `redis.cache.r4.large.hourly_price` | 0.228 |
| `redis.cache.r4.xlarge.hourly_price` | 0.455 |
| `redis.cache.r5.12xlarge.hourly_price` | 5.184 |
| `redis.cache.r5.24xlarge.hourly_price` | 10.368 |
| `redis.cache.r5.2xlarge.hourly_price` | 0.862 |
| `redis.cache.r5.4xlarge.hourly_price` | 1.724 |
| `redis.cache.r5.large.hourly_price` | 0.216 |
| `redis.cache.r5.xlarge.hourly_price` | 0.431 |
| `redis.cache.r6g.12xlarge.hourly_price` | 4.925 |
| `redis.cache.r6g.16xlarge.hourly_price` | 6.567 |
| `redis.cache.r6g.2xlarge.hourly_price` | 0.821 |
| `redis.cache.r6g.4xlarge.hourly_price` | 1.642 |
| `redis.cache.r6g.8xlarge.hourly_price` | 3.284 |
| `redis.cache.r6g.large.hourly_price` | 0.206 |
| `redis.cache.r6g.xlarge.hourly_price` | 0.411 |
| `redis.cache.r6gd.12xlarge.hourly_price` | 9.358 |
| `redis.cache.r6gd.16xlarge.hourly_price` | 12.477 |
| `redis.cache.r6gd.2xlarge.hourly_price` | 1.56 |
| `redis.cache.r6gd.4xlarge.hourly_price` | 3.12 |
| `redis.cache.r6gd.8xlarge.hourly_price` | 6.24 |
| `redis.cache.r6gd.xlarge.hourly_price` | 0.781 |
| `redis.cache.r7g.12xlarge.hourly_price` | 5.235 |
| `redis.cache.r7g.16xlarge.hourly_price` | 6.981 |
| `redis.cache.r7g.2xlarge.hourly_price` | 0.873 |
| `redis.cache.r7g.4xlarge.hourly_price` | 1.745 |
| `redis.cache.r7g.8xlarge.hourly_price` | 3.491 |
| `redis.cache.r7g.large.hourly_price` | 0.219 |
| `redis.cache.r7g.xlarge.hourly_price` | 0.437 |
| `redis.cache.t2.medium.hourly_price` | 0.068 |
| `redis.cache.t2.micro.hourly_price` | 0.017 |
| `redis.cache.t2.small.hourly_price` | 0.034 |
| `redis.cache.t3.medium.hourly_price` | 0.068 |
| `redis.cache.t3.micro.hourly_price` | 0.017 |
| `redis.cache.t3.small.hourly_price` | 0.034 |
| `redis.cache.t4g.medium.hourly_price` | 0.065 |
| `redis.cache.t4g.micro.hourly_price` | 0.016 |
| `redis.cache.t4g.small.hourly_price` | 0.032 |

### `elb`

36 regions; 6 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `application.hourly_price` | 0.0225 |
| `application.lcu_hour_price` | 0.008 |
| `gateway.glcu_hour_price` | 0.004 |
| `gateway.hourly_price` | 0.0125 |
| `network.hourly_price` | 0.0225 |
| `network.nlcu_hour_price` | 0.006 |

### `glue`

36 regions; 5 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `catalog.requests_per_million` | 1 |
| `catalog.storage_per_100000_objects_month` | 1 |
| `crawler_per_dpu_hour` | 0.44 |
| `etl_flex_per_dpu_hour` | 0.29 |
| `etl_per_dpu_hour` | 0.44 |

### `kms`

36 regions; 3 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `asymmetric_requests_per_10000` | 0.15 |
| `key_per_month` | 1 |
| `requests_per_10000` | 0.03 |

### `lambda`

36 regions; 9 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `base_hourly_rates.1024.hourly_price` | 0.06 |
| `base_hourly_rates.128.hourly_price` | 0.0075 |
| `base_hourly_rates.2048.hourly_price` | 0.12 |
| `base_hourly_rates.256.hourly_price` | 0.015 |
| `base_hourly_rates.3072.hourly_price` | 0.18 |
| `base_hourly_rates.4096.hourly_price` | 0.24 |
| `base_hourly_rates.512.hourly_price` | 0.03 |
| `pricing.duration_price_per_gb_second` | 1.66667e-05 |
| `pricing.request_price_per_request` | 2e-07 |

### `natgateway`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `data_processing_per_gb` | 0.045 |
| `hourly_price` | 0.045 |

### `opensearch`

36 regions; 239 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `instance.c4.2xlarge.search.hourly_price` | 0.587 |
| `instance.c4.4xlarge.search.hourly_price` | 1.174 |
| `instance.c4.8xlarge.search.hourly_price` | 2.347 |
| `instance.c4.large.search.hourly_price` | 0.148 |
| `instance.c4.xlarge.search.hourly_price` | 0.294 |
| `instance.c5.18xlarge.search.hourly_price` | 4.514 |
| `instance.c5.2xlarge.search.hourly_price` | 0.502 |
| `instance.c5.4xlarge.search.hourly_price` | 1.003 |
| `instance.c5.9xlarge.search.hourly_price` | 2.257 |
| `instance.c5.large.search.hourly_price` | 0.125 |
| `instance.c5.xlarge.search.hourly_price` | 0.251 |
| `instance.c6g.12xlarge.search.hourly_price` | 2.709 |
| `instance.c6g.2xlarge.search.hourly_price` | 0.452 |
| `instance.c6g.4xlarge.search.hourly_price` | 0.903 |
| `instance.c6g.8xlarge.search.hourly_price` | 1.806 |
| `instance.c6g.large.search.hourly_price` | 0.113 |
| `instance.c6g.xlarge.search.hourly_price` | 0.226 |
| `instance.c7g.12xlarge.search.hourly_price` | 2.888 |
| `instance.c7g.16xlarge.search.hourly_price` | 3.851 |
| `instance.c7g.2xlarge.search.hourly_price` | 0.481 |
| `instance.c7g.4xlarge.search.hourly_price` | 0.963 |
| `instance.c7g.8xlarge.search.hourly_price` | 1.926 |
| `instance.c7g.large.search.hourly_price` | 0.12 |
| `instance.c7g.xlarge.search.hourly_price` | 0.241 |
| `instance.c7i.12xlarge.search.hourly_price` | 3.427 |
| `instance.c7i.16xlarge.search.hourly_price` | 4.57 |
| `instance.c7i.2xlarge.search.hourly_price` | 0.571 |
| `instance.c7i.4xlarge.search.hourly_price` | 1.142 |
| `instance.c7i.8xlarge.search.hourly_price` | 2.285 |
| `instance.c7i.large.search.hourly_price` | 0.143 |
| `instance.c7i.xlarge.search.hourly_price` | 0.286 |
| `instance.c8g.12xlarge.search.hourly_price` | 3.178 |
| `instance.c8g.16xlarge.search.hourly_price` | 4.237 |
| `instance.c8g.2xlarge.search.hourly_price` | 0.53 |
| `instance.c8g.4xlarge.search.hourly_price` | 1.06 |
| `instance.c8g.8xlarge.search.hourly_price` | 2.119 |
| `instance.c8g.large.search.hourly_price` | 0.133 |
| `instance.c8g.xlarge.search.hourly_price` | 0.265 |
| `instance.i2.2xlarge.search.hourly_price` | 2.387 |
| `instance.i2.xlarge.search.hourly_price` | 1.194 |
| `instance.i3.16xlarge.search.hourly_price` | 7.987 |
| `instance.i3.2xlarge.search.hourly_price` | 0.998 |
| `instance.i3.4xlarge.search.hourly_price` | 1.997 |
| `instance.i3.8xlarge.search.hourly_price` | 3.994 |
| `instance.i3.large.search.hourly_price` | 0.25 |
| `instance.i3.xlarge.search.hourly_price` | 0.499 |
| `instance.i4g.16xlarge.search.hourly_price` | 7.907 |
| `instance.i4g.2xlarge.search.hourly_price` | 0.988 |
| `instance.i4g.4xlarge.search.hourly_price` | 1.977 |
| `instance.i4g.8xlarge.search.hourly_price` | 3.954 |
| `instance.i4g.large.search.hourly_price` | 0.247 |
| `instance.i4g.xlarge.search.hourly_price` | 0.494 |
| `instance.i4i.12xlarge.search.hourly_price` | 6.589 |
| `instance.i4i.16xlarge.search.hourly_price` | 8.786 |
| `instance.i4i.24xlarge.search.hourly_price` | 13.179 |
| `instance.i4i.2xlarge.search.hourly_price` | 1.098 |
| `instance.i4i.32xlarge.search.hourly_price` | 17.572 |
| `instance.i4i.4xlarge.search.hourly_price` | 2.197 |
| `instance.i4i.8xlarge.search.hourly_price` | 4.394 |
| `instance.i4i.large.search.hourly_price` | 0.275 |
| `instance.i4i.xlarge.search.hourly_price` | 0.549 |
| `instance.i7i.12xlarge.search.hourly_price` | 7.248 |
| `instance.i7i.16xlarge.search.hourly_price` | 9.664 |
| `instance.i7i.2xlarge.search.hourly_price` | 1.208 |
| `instance.i7i.4xlarge.search.hourly_price` | 2.416 |
| `instance.i7i.8xlarge.search.hourly_price` | 4.832 |
| `instance.i7i.large.search.hourly_price` | 0.302 |
| `instance.i7i.xlarge.search.hourly_price` | 0.604 |
| `instance.i8g.12xlarge.search.hourly_price` | 6.589 |
| `instance.i8g.16xlarge.search.hourly_price` | 8.786 |
| `instance.i8g.2xlarge.search.hourly_price` | 1.098 |
| `instance.i8g.4xlarge.search.hourly_price` | 2.196 |
| `instance.i8g.8xlarge.search.hourly_price` | 4.393 |
| `instance.i8g.large.search.hourly_price` | 0.275 |
| `instance.i8g.xlarge.search.hourly_price` | 0.549 |
| `instance.i8ge.12xlarge.search.hourly_price` | 9.112 |
| `instance.i8ge.18xlarge.search.hourly_price` | 13.668 |
| `instance.i8ge.2xlarge.search.hourly_price` | 1.519 |
| `instance.i8ge.3xlarge.search.hourly_price` | 2.278 |
| `instance.i8ge.6xlarge.search.hourly_price` | 4.556 |
| `instance.i8ge.large.search.hourly_price` | 0.38 |
| `instance.i8ge.xlarge.search.hourly_price` | 0.759 |
| `instance.im4gn.16xlarge.search.hourly_price` | 8.731 |
| `instance.im4gn.2xlarge.search.hourly_price` | 1.091 |
| `instance.im4gn.4xlarge.search.hourly_price` | 2.183 |
| `instance.im4gn.8xlarge.search.hourly_price` | 4.366 |
| `instance.im4gn.large.search.hourly_price` | 0.273 |
| `instance.im4gn.xlarge.search.hourly_price` | 0.546 |
| `instance.m3.2xlarge.search.hourly_price` | 0.752 |
| `instance.m3.large.search.hourly_price` | 0.188 |
| `instance.m3.medium.search.hourly_price` | 0.094 |
| `instance.m3.xlarge.search.hourly_price` | 0.376 |
| `instance.m4.10xlarge.search.hourly_price` | 3.017 |
| `instance.m4.2xlarge.search.hourly_price` | 0.603 |
| `instance.m4.4xlarge.search.hourly_price` | 1.207 |
| `instance.m4.large.search.hourly_price` | 0.151 |
| `instance.m4.xlarge.search.hourly_price` | 0.301 |
| `instance.m5.12xlarge.search.hourly_price` | 3.398 |
| `instance.m5.2xlarge.search.hourly_price` | 0.566 |
| `instance.m5.4xlarge.search.hourly_price` | 1.133 |
| `instance.m5.large.search.hourly_price` | 0.142 |
| `instance.m5.xlarge.search.hourly_price` | 0.283 |
| `instance.m6g.12xlarge.search.hourly_price` | 3.068 |
| `instance.m6g.2xlarge.search.hourly_price` | 0.511 |
| `instance.m6g.4xlarge.search.hourly_price` | 1.023 |
| `instance.m6g.8xlarge.search.hourly_price` | 2.045 |
| `instance.m6g.large.search.hourly_price` | 0.128 |
| `instance.m6g.xlarge.search.hourly_price` | 0.256 |
| `instance.m7g.12xlarge.search.hourly_price` | 3.251 |
| `instance.m7g.16xlarge.search.hourly_price` | 4.335 |
| `instance.m7g.2xlarge.search.hourly_price` | 0.542 |
| `instance.m7g.4xlarge.search.hourly_price` | 1.084 |
| `instance.m7g.8xlarge.search.hourly_price` | 2.167 |
| `instance.m7g.large.search.hourly_price` | 0.135 |
| `instance.m7g.medium.search.hourly_price` | 0.068 |
| `instance.m7g.xlarge.search.hourly_price` | 0.271 |
| `instance.m7i.12xlarge.search.hourly_price` | 3.871 |
| `instance.m7i.16xlarge.search.hourly_price` | 5.161 |
| `instance.m7i.2xlarge.search.hourly_price` | 0.645 |
| `instance.m7i.4xlarge.search.hourly_price` | 1.29 |
| `instance.m7i.8xlarge.search.hourly_price` | 2.58 |
| `instance.m7i.large.search.hourly_price` | 0.161 |
| `instance.m7i.xlarge.search.hourly_price` | 0.323 |
| `instance.m8g.12xlarge.search.hourly_price` | 3.577 |
| `instance.m8g.16xlarge.search.hourly_price` | 4.769 |
| `instance.m8g.2xlarge.search.hourly_price` | 0.597 |
| `instance.m8g.4xlarge.search.hourly_price` | 1.193 |
| `instance.m8g.8xlarge.search.hourly_price` | 2.385 |
| `instance.m8g.large.search.hourly_price` | 0.15 |
| `instance.m8g.medium.search.hourly_price` | 0.075 |
| `instance.m8g.xlarge.search.hourly_price` | 0.299 |
| `instance.oi2.12xlarge.search.hourly_price` | 7.00128 |
| `instance.oi2.16xlarge.search.hourly_price` | 9.33504 |
| `instance.oi2.24xlarge.search.hourly_price` | 14.0026 |
| `instance.oi2.2xlarge.search.hourly_price` | 1.16688 |
| `instance.oi2.4xlarge.search.hourly_price` | 2.33376 |
| `instance.oi2.8xlarge.search.hourly_price` | 4.66752 |
| `instance.oi2.large.search.hourly_price` | 0.29172 |
| `instance.oi2.xlarge.search.hourly_price` | 0.58344 |
| `instance.om2.12xlarge.search.hourly_price` | 3.662 |
| `instance.om2.16xlarge.search.hourly_price` | 4.883 |
| `instance.om2.2xlarge.search.hourly_price` | 0.61 |
| `instance.om2.4xlarge.search.hourly_price` | 1.221 |
| `instance.om2.8xlarge.search.hourly_price` | 2.441 |
| `instance.om2.large.search.hourly_price` | 0.153 |
| `instance.om2.xlarge.search.hourly_price` | 0.305 |
| `instance.or1.12xlarge.search.hourly_price` | 5.02 |
| `instance.or1.16xlarge.search.hourly_price` | 6.683 |
| `instance.or1.2xlarge.search.hourly_price` | 0.836 |
| `instance.or1.4xlarge.search.hourly_price` | 1.674 |
| `instance.or1.8xlarge.search.hourly_price` | 3.346 |
| `instance.or1.large.search.hourly_price` | 0.209 |
| `instance.or1.medium.search.hourly_price` | 0.105 |
| `instance.or1.xlarge.search.hourly_price` | 0.419 |
| `instance.or2.12xlarge.search.hourly_price` | 4.8 |
| `instance.or2.16xlarge.search.hourly_price` | 6.4 |
| `instance.or2.2xlarge.search.hourly_price` | 0.8 |
| `instance.or2.4xlarge.search.hourly_price` | 1.6 |
| `instance.or2.8xlarge.search.hourly_price` | 3.2 |
| `instance.or2.large.search.hourly_price` | 0.2 |
| `instance.or2.medium.search.hourly_price` | 0.1 |
| `instance.or2.xlarge.search.hourly_price` | 0.401 |
| `instance.r3.2xlarge.search.hourly_price` | 0.98 |
| `instance.r3.4xlarge.search.hourly_price` | 1.96 |
| `instance.r3.8xlarge.search.hourly_price` | 3.92 |
| `instance.r3.large.search.hourly_price` | 0.245 |
| `instance.r3.xlarge.search.hourly_price` | 0.49 |
| `instance.r4.16xlarge.search.hourly_price` | 6.278 |
| `instance.r4.2xlarge.search.hourly_price` | 0.785 |
| `instance.r4.4xlarge.search.hourly_price` | 1.569 |
| `instance.r4.8xlarge.search.hourly_price` | 3.139 |
| `instance.r4.large.search.hourly_price` | 0.196 |
| `instance.r4.xlarge.search.hourly_price` | 0.392 |
| `instance.r5.12xlarge.search.hourly_price` | 4.46 |
| `instance.r5.2xlarge.search.hourly_price` | 0.743 |
| `instance.r5.4xlarge.search.hourly_price` | 1.487 |
| `instance.r5.large.search.hourly_price` | 0.186 |
| `instance.r5.xlarge.search.hourly_price` | 0.372 |
| `instance.r6g.12xlarge.search.hourly_price` | 4.016 |
| `instance.r6g.2xlarge.search.hourly_price` | 0.669 |
| `instance.r6g.4xlarge.search.hourly_price` | 1.339 |
| `instance.r6g.8xlarge.search.hourly_price` | 2.677 |
| `instance.r6g.large.search.hourly_price` | 0.167 |
| `instance.r6g.xlarge.search.hourly_price` | 0.335 |
| `instance.r6gd.12xlarge.search.hourly_price` | 4.59 |
| `instance.r6gd.16xlarge.search.hourly_price` | 6.119 |
| `instance.r6gd.2xlarge.search.hourly_price` | 0.765 |
| `instance.r6gd.4xlarge.search.hourly_price` | 1.53 |
| `instance.r6gd.8xlarge.search.hourly_price` | 3.06 |
| `instance.r6gd.large.search.hourly_price` | 0.191 |
| `instance.r6gd.xlarge.search.hourly_price` | 0.382 |
| `instance.r7g.12xlarge.search.hourly_price` | 4.267 |
| `instance.r7g.16xlarge.search.hourly_price` | 5.689 |
| `instance.r7g.2xlarge.search.hourly_price` | 0.711 |
| `instance.r7g.4xlarge.search.hourly_price` | 1.422 |
| `instance.r7g.8xlarge.search.hourly_price` | 2.845 |
| `instance.r7g.large.search.hourly_price` | 0.178 |
| `instance.r7g.medium.search.hourly_price` | 0.089 |
| `instance.r7g.xlarge.search.hourly_price` | 0.356 |
| `instance.r7gd.12xlarge.search.hourly_price` | 5.421 |
| `instance.r7gd.16xlarge.search.hourly_price` | 7.229 |
| `instance.r7gd.2xlarge.search.hourly_price` | 0.904 |
| `instance.r7gd.4xlarge.search.hourly_price` | 1.807 |
| `instance.r7gd.8xlarge.search.hourly_price` | 3.614 |
| `instance.r7gd.large.search.hourly_price` | 0.226 |
| `instance.r7gd.medium.search.hourly_price` | 0.113 |
| `instance.r7gd.xlarge.search.hourly_price` | 0.452 |
| `instance.r7i.12xlarge.search.hourly_price` | 5.08 |
| `instance.r7i.16xlarge.search.hourly_price` | 6.774 |
| `instance.r7i.2xlarge.search.hourly_price` | 0.847 |
| `instance.r7i.4xlarge.search.hourly_price` | 1.693 |
| `instance.r7i.8xlarge.search.hourly_price` | 3.387 |
| `instance.r7i.large.search.hourly_price` | 0.212 |
| `instance.r7i.xlarge.search.hourly_price` | 0.423 |
| `instance.r8g.12xlarge.search.hourly_price` | 4.694 |
| `instance.r8g.16xlarge.search.hourly_price` | 6.259 |
| `instance.r8g.2xlarge.search.hourly_price` | 0.783 |
| `instance.r8g.4xlarge.search.hourly_price` | 1.565 |
| `instance.r8g.8xlarge.search.hourly_price` | 3.13 |
| `instance.r8g.large.search.hourly_price` | 0.196 |
| `instance.r8g.medium.search.hourly_price` | 0.098 |
| `instance.r8g.xlarge.search.hourly_price` | 0.392 |
| `instance.r8gd.12xlarge.search.hourly_price` | 5.855 |
| `instance.r8gd.16xlarge.search.hourly_price` | 7.807 |
| `instance.r8gd.2xlarge.search.hourly_price` | 0.976 |
| `instance.r8gd.4xlarge.search.hourly_price` | 1.952 |
| `instance.r8gd.8xlarge.search.hourly_price` | 3.904 |
| `instance.r8gd.large.search.hourly_price` | 0.244 |
| `instance.r8gd.medium.search.hourly_price` | 0.122 |
| `instance.r8gd.xlarge.search.hourly_price` | 0.488 |
| `instance.t2.medium.search.hourly_price` | 0.073 |
| `instance.t2.micro.search.hourly_price` | 0.018 |
| `instance.t2.small.search.hourly_price` | 0.036 |
| `instance.t3.medium.search.hourly_price` | 0.073 |
| `instance.t3.small.search.hourly_price` | 0.036 |
| `instance.ultrawarm1.large.search.hourly_price` | 2.68 |
| `instance.ultrawarm1.medium.search.hourly_price` | 0.238 |
| `storage.gp2_gb_month` | 0.135 |
| `storage.gp3_gb_month` | 0.122 |

### `rds`

36 regions; 1467 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `aurora.backup_per_gb_month` | 0.021 |
| `aurora.instances.db.r3.2xlarge.hourly_price` | 1.16 |
| `aurora.instances.db.r3.4xlarge.hourly_price` | 2.32 |
| `aurora.instances.db.r3.8xlarge.hourly_price` | 4.64 |
| `aurora.instances.db.r3.large.hourly_price` | 0.29 |
| `aurora.instances.db.r3.xlarge.hourly_price` | 0.58 |
| `aurora.instances.db.r4.16xlarge.hourly_price` | 9.28 |
| `aurora.instances.db.r4.2xlarge.hourly_price` | 1.16 |
| `aurora.instances.db.r4.4xlarge.hourly_price` | 2.32 |
| `aurora.instances.db.r4.8xlarge.hourly_price` | 4.64 |
| `aurora.instances.db.r4.large.hourly_price` | 0.29 |
| `aurora.instances.db.r4.xlarge.hourly_price` | 0.58 |
| `aurora.instances.db.r5.12xlarge.hourly_price` | 6.96 |
| `aurora.instances.db.r5.12xlarge.io_optimized_hourly_price` | 9.048 |
| `aurora.instances.db.r5.16xlarge.hourly_price` | 9.28 |
| `aurora.instances.db.r5.16xlarge.io_optimized_hourly_price` | 12.064 |
| `aurora.instances.db.r5.24xlarge.hourly_price` | 13.92 |
| `aurora.instances.db.r5.24xlarge.io_optimized_hourly_price` | 18.096 |
| `aurora.instances.db.r5.2xlarge.hourly_price` | 1.16 |
| `aurora.instances.db.r5.2xlarge.io_optimized_hourly_price` | 1.508 |
| `aurora.instances.db.r5.4xlarge.hourly_price` | 2.32 |
| `aurora.instances.db.r5.4xlarge.io_optimized_hourly_price` | 3.016 |
| `aurora.instances.db.r5.8xlarge.hourly_price` | 4.64 |
| `aurora.instances.db.r5.8xlarge.io_optimized_hourly_price` | 6.032 |
| `aurora.instances.db.r5.large.hourly_price` | 0.29 |
| `aurora.instances.db.r5.large.io_optimized_hourly_price` | 0.377 |
| `aurora.instances.db.r5.xlarge.hourly_price` | 0.58 |
| `aurora.instances.db.r5.xlarge.io_optimized_hourly_price` | 0.754 |
| `aurora.instances.db.r6g.12xlarge.hourly_price` | 6.229 |
| `aurora.instances.db.r6g.12xlarge.io_optimized_hourly_price` | 8.098 |
| `aurora.instances.db.r6g.16xlarge.hourly_price` | 8.306 |
| `aurora.instances.db.r6g.16xlarge.io_optimized_hourly_price` | 10.798 |
| `aurora.instances.db.r6g.2xlarge.hourly_price` | 1.038 |
| `aurora.instances.db.r6g.2xlarge.io_optimized_hourly_price` | 1.349 |
| `aurora.instances.db.r6g.4xlarge.hourly_price` | 2.076 |
| `aurora.instances.db.r6g.4xlarge.io_optimized_hourly_price` | 2.699 |
| `aurora.instances.db.r6g.8xlarge.hourly_price` | 4.153 |
| `aurora.instances.db.r6g.8xlarge.io_optimized_hourly_price` | 5.399 |
| `aurora.instances.db.r6g.large.hourly_price` | 0.26 |
| `aurora.instances.db.r6g.large.io_optimized_hourly_price` | 0.338 |
| `aurora.instances.db.r6g.xlarge.hourly_price` | 0.519 |
| `aurora.instances.db.r6g.xlarge.io_optimized_hourly_price` | 0.675 |
| `aurora.instances.db.r6gd.12xlarge.hourly_price` | 7.488 |
| `aurora.instances.db.r6gd.12xlarge.io_optimized_hourly_price` | 9.734 |
| `aurora.instances.db.r6gd.16xlarge.hourly_price` | 9.984 |
| `aurora.instances.db.r6gd.16xlarge.io_optimized_hourly_price` | 12.979 |
| `aurora.instances.db.r6gd.2xlarge.hourly_price` | 1.248 |
| `aurora.instances.db.r6gd.2xlarge.io_optimized_hourly_price` | 1.622 |
| `aurora.instances.db.r6gd.4xlarge.hourly_price` | 2.496 |
| `aurora.instances.db.r6gd.4xlarge.io_optimized_hourly_price` | 3.245 |
| `aurora.instances.db.r6gd.8xlarge.hourly_price` | 4.992 |
| `aurora.instances.db.r6gd.8xlarge.io_optimized_hourly_price` | 6.49 |
| `aurora.instances.db.r6gd.xlarge.hourly_price` | 0.624 |
| `aurora.instances.db.r6gd.xlarge.io_optimized_hourly_price` | 0.811 |
| `aurora.instances.db.r6i.12xlarge.hourly_price` | 6.96 |
| `aurora.instances.db.r6i.12xlarge.io_optimized_hourly_price` | 9.048 |
| `aurora.instances.db.r6i.16xlarge.hourly_price` | 9.28 |
| `aurora.instances.db.r6i.16xlarge.io_optimized_hourly_price` | 12.064 |
| `aurora.instances.db.r6i.24xlarge.hourly_price` | 13.92 |
| `aurora.instances.db.r6i.24xlarge.io_optimized_hourly_price` | 18.096 |
| `aurora.instances.db.r6i.2xlarge.hourly_price` | 1.16 |
| `aurora.instances.db.r6i.2xlarge.io_optimized_hourly_price` | 1.508 |
| `aurora.instances.db.r6i.32xlarge.hourly_price` | 18.56 |
| `aurora.instances.db.r6i.32xlarge.io_optimized_hourly_price` | 24.128 |
| `aurora.instances.db.r6i.4xlarge.hourly_price` | 2.32 |
| `aurora.instances.db.r6i.4xlarge.io_optimized_hourly_price` | 3.016 |
| `aurora.instances.db.r6i.8xlarge.hourly_price` | 4.64 |
| `aurora.instances.db.r6i.8xlarge.io_optimized_hourly_price` | 6.032 |
| `aurora.instances.db.r6i.large.hourly_price` | 0.29 |
| `aurora.instances.db.r6i.large.io_optimized_hourly_price` | 0.377 |
| `aurora.instances.db.r6i.xlarge.hourly_price` | 0.58 |
| `aurora.instances.db.r6i.xlarge.io_optimized_hourly_price` | 0.754 |
| `aurora.instances.db.r6id.24xlarge.hourly_price` | 16.704 |
| `aurora.instances.db.r6id.24xlarge.io_optimized_hourly_price` | 21.715 |
| `aurora.instances.db.r6id.32xlarge.hourly_price` | 22.272 |
| `aurora.instances.db.r6id.32xlarge.io_optimized_hourly_price` | 28.954 |
| `aurora.instances.db.r7g.12xlarge.hourly_price` | 6.633 |
| `aurora.instances.db.r7g.12xlarge.io_optimized_hourly_price` | 8.623 |
| `aurora.instances.db.r7g.16xlarge.hourly_price` | 8.844 |
| `aurora.instances.db.r7g.16xlarge.io_optimized_hourly_price` | 11.497 |
| `aurora.instances.db.r7g.2xlarge.hourly_price` | 1.106 |
| `aurora.instances.db.r7g.2xlarge.io_optimized_hourly_price` | 1.437 |
| `aurora.instances.db.r7g.4xlarge.hourly_price` | 2.211 |
| `aurora.instances.db.r7g.4xlarge.io_optimized_hourly_price` | 2.874 |
| `aurora.instances.db.r7g.8xlarge.hourly_price` | 4.422 |
| `aurora.instances.db.r7g.8xlarge.io_optimized_hourly_price` | 5.749 |
| `aurora.instances.db.r7g.large.hourly_price` | 0.276 |
| `aurora.instances.db.r7g.large.io_optimized_hourly_price` | 0.359 |
| `aurora.instances.db.r7g.xlarge.hourly_price` | 0.553 |
| `aurora.instances.db.r7g.xlarge.io_optimized_hourly_price` | 0.719 |
| `aurora.instances.db.r7i.12xlarge.hourly_price` | 6.96 |
| `aurora.instances.db.r7i.12xlarge.io_optimized_hourly_price` | 9.048 |
| `aurora.instances.db.r7i.16xlarge.hourly_price` | 9.28 |
| `aurora.instances.db.r7i.16xlarge.io_optimized_hourly_price` | 12.064 |
| `aurora.instances.db.r7i.24xlarge.hourly_price` | 13.92 |
| `aurora.instances.db.r7i.24xlarge.io_optimized_hourly_price` | 18.096 |
| `aurora.instances.db.r7i.2xlarge.hourly_price` | 1.16 |
| `aurora.instances.db.r7i.2xlarge.io_optimized_hourly_price` | 1.508 |
| `aurora.instances.db.r7i.48xlarge.hourly_price` | 27.84 |
| `aurora.instances.db.r7i.48xlarge.io_optimized_hourly_price` | 36.192 |
| `aurora.instances.db.r7i.4xlarge.hourly_price` | 2.32 |
| `aurora.instances.db.r7i.4xlarge.io_optimized_hourly_price` | 3.016 |
| `aurora.instances.db.r7i.8xlarge.hourly_price` | 4.64 |
| `aurora.instances.db.r7i.8xlarge.io_optimized_hourly_price` | 6.032 |
| `aurora.instances.db.r7i.large.hourly_price` | 0.29 |
| `aurora.instances.db.r7i.large.io_optimized_hourly_price` | 0.377 |
| `aurora.instances.db.r7i.xlarge.hourly_price` | 0.58 |
| `aurora.instances.db.r7i.xlarge.io_optimized_hourly_price` | 0.754 |
| `aurora.instances.db.r8a.12xlarge.hourly_price` | 8.4048 |
| `aurora.instances.db.r8a.12xlarge.io_optimized_hourly_price` | 10.9272 |
| `aurora.instances.db.r8a.16xlarge.hourly_price` | 11.2064 |
| `aurora.instances.db.r8a.16xlarge.io_optimized_hourly_price` | 14.5696 |
| `aurora.instances.db.r8a.24xlarge.hourly_price` | 16.8096 |
| `aurora.instances.db.r8a.24xlarge.io_optimized_hourly_price` | 21.8544 |
| `aurora.instances.db.r8a.2xlarge.hourly_price` | 1.4008 |
| `aurora.instances.db.r8a.2xlarge.io_optimized_hourly_price` | 1.8212 |
| `aurora.instances.db.r8a.48xlarge.hourly_price` | 33.6192 |
| `aurora.instances.db.r8a.48xlarge.io_optimized_hourly_price` | 43.7088 |
| `aurora.instances.db.r8a.4xlarge.hourly_price` | 2.8016 |
| `aurora.instances.db.r8a.4xlarge.io_optimized_hourly_price` | 3.6424 |
| `aurora.instances.db.r8a.8xlarge.hourly_price` | 5.6032 |
| `aurora.instances.db.r8a.8xlarge.io_optimized_hourly_price` | 7.2848 |
| `aurora.instances.db.r8a.large.hourly_price` | 0.3502 |
| `aurora.instances.db.r8a.large.io_optimized_hourly_price` | 0.4553 |
| `aurora.instances.db.r8a.xlarge.hourly_price` | 0.7004 |
| `aurora.instances.db.r8a.xlarge.io_optimized_hourly_price` | 0.9106 |
| `aurora.instances.db.r8g.12xlarge.hourly_price` | 6.624 |
| `aurora.instances.db.r8g.12xlarge.io_optimized_hourly_price` | 8.616 |
| `aurora.instances.db.r8g.16xlarge.hourly_price` | 8.832 |
| `aurora.instances.db.r8g.16xlarge.io_optimized_hourly_price` | 11.488 |
| `aurora.instances.db.r8g.24xlarge.hourly_price` | 13.248 |
| `aurora.instances.db.r8g.24xlarge.io_optimized_hourly_price` | 17.232 |
| `aurora.instances.db.r8g.2xlarge.hourly_price` | 1.104 |
| `aurora.instances.db.r8g.2xlarge.io_optimized_hourly_price` | 1.436 |
| `aurora.instances.db.r8g.48xlarge.hourly_price` | 26.496 |
| `aurora.instances.db.r8g.48xlarge.io_optimized_hourly_price` | 34.464 |
| `aurora.instances.db.r8g.4xlarge.hourly_price` | 2.208 |
| `aurora.instances.db.r8g.4xlarge.io_optimized_hourly_price` | 2.872 |
| `aurora.instances.db.r8g.8xlarge.hourly_price` | 4.416 |
| `aurora.instances.db.r8g.8xlarge.io_optimized_hourly_price` | 5.744 |
| `aurora.instances.db.r8g.large.hourly_price` | 0.276 |
| `aurora.instances.db.r8g.large.io_optimized_hourly_price` | 0.359 |
| `aurora.instances.db.r8g.xlarge.hourly_price` | 0.552 |
| `aurora.instances.db.r8g.xlarge.io_optimized_hourly_price` | 0.718 |
| `aurora.instances.db.r8gd.12xlarge.hourly_price` | 7.488 |
| `aurora.instances.db.r8gd.12xlarge.io_optimized_hourly_price` | 9.7344 |
| `aurora.instances.db.r8gd.16xlarge.hourly_price` | 9.984 |
| `aurora.instances.db.r8gd.16xlarge.io_optimized_hourly_price` | 12.9792 |
| `aurora.instances.db.r8gd.24xlarge.hourly_price` | 14.976 |
| `aurora.instances.db.r8gd.24xlarge.io_optimized_hourly_price` | 19.4688 |
| `aurora.instances.db.r8gd.2xlarge.hourly_price` | 1.248 |
| `aurora.instances.db.r8gd.2xlarge.io_optimized_hourly_price` | 1.6224 |
| `aurora.instances.db.r8gd.48xlarge.hourly_price` | 29.952 |
| `aurora.instances.db.r8gd.48xlarge.io_optimized_hourly_price` | 38.9376 |
| `aurora.instances.db.r8gd.4xlarge.hourly_price` | 2.496 |
| `aurora.instances.db.r8gd.4xlarge.io_optimized_hourly_price` | 3.2448 |
| `aurora.instances.db.r8gd.8xlarge.hourly_price` | 4.992 |
| `aurora.instances.db.r8gd.8xlarge.io_optimized_hourly_price` | 6.4896 |
| `aurora.instances.db.r8gd.xlarge.hourly_price` | 0.624 |
| `aurora.instances.db.r8gd.xlarge.io_optimized_hourly_price` | 0.8112 |
| `aurora.instances.db.r9g.12xlarge.hourly_price` | 6.6576 |
| `aurora.instances.db.r9g.12xlarge.io_optimized_hourly_price` | 8.6592 |
| `aurora.instances.db.r9g.16xlarge.hourly_price` | 8.8768 |
| `aurora.instances.db.r9g.16xlarge.io_optimized_hourly_price` | 11.5456 |
| `aurora.instances.db.r9g.24xlarge.hourly_price` | 13.3152 |
| `aurora.instances.db.r9g.24xlarge.io_optimized_hourly_price` | 17.3184 |
| `aurora.instances.db.r9g.2xlarge.hourly_price` | 1.1096 |
| `aurora.instances.db.r9g.2xlarge.io_optimized_hourly_price` | 1.4432 |
| `aurora.instances.db.r9g.48xlarge.hourly_price` | 26.6304 |
| `aurora.instances.db.r9g.48xlarge.io_optimized_hourly_price` | 34.6368 |
| `aurora.instances.db.r9g.4xlarge.hourly_price` | 2.2192 |
| `aurora.instances.db.r9g.4xlarge.io_optimized_hourly_price` | 2.8864 |
| `aurora.instances.db.r9g.8xlarge.hourly_price` | 4.4384 |
| `aurora.instances.db.r9g.8xlarge.io_optimized_hourly_price` | 5.7728 |
| `aurora.instances.db.r9g.large.hourly_price` | 0.2774 |
| `aurora.instances.db.r9g.large.io_optimized_hourly_price` | 0.3608 |
| `aurora.instances.db.r9g.xlarge.hourly_price` | 0.5548 |
| `aurora.instances.db.r9g.xlarge.io_optimized_hourly_price` | 0.7216 |
| `aurora.instances.db.t2.medium.hourly_price` | 0.082 |
| `aurora.instances.db.t2.small.hourly_price` | 0.041 |
| `aurora.instances.db.t3.large.hourly_price` | 0.164 |
| `aurora.instances.db.t3.large.io_optimized_hourly_price` | 0.213 |
| `aurora.instances.db.t3.medium.hourly_price` | 0.082 |
| `aurora.instances.db.t3.medium.io_optimized_hourly_price` | 0.107 |
| `aurora.instances.db.t3.small.hourly_price` | 0.041 |
| `aurora.instances.db.t3.small.io_optimized_hourly_price` | 0.053 |
| `aurora.instances.db.t4g.large.hourly_price` | 0.146 |
| `aurora.instances.db.t4g.large.io_optimized_hourly_price` | 0.19 |
| `aurora.instances.db.t4g.medium.hourly_price` | 0.073 |
| `aurora.instances.db.t4g.medium.io_optimized_hourly_price` | 0.095 |
| `aurora.instances.db.x2g.12xlarge.hourly_price` | 9.048 |
| `aurora.instances.db.x2g.12xlarge.io_optimized_hourly_price` | 11.762 |
| `aurora.instances.db.x2g.16xlarge.hourly_price` | 12.064 |
| `aurora.instances.db.x2g.16xlarge.io_optimized_hourly_price` | 15.683 |
| `aurora.instances.db.x2g.2xlarge.hourly_price` | 1.508 |
| `aurora.instances.db.x2g.2xlarge.io_optimized_hourly_price` | 1.96 |
| `aurora.instances.db.x2g.4xlarge.hourly_price` | 3.016 |
| `aurora.instances.db.x2g.4xlarge.io_optimized_hourly_price` | 3.921 |
| `aurora.instances.db.x2g.8xlarge.hourly_price` | 6.032 |
| `aurora.instances.db.x2g.8xlarge.io_optimized_hourly_price` | 7.842 |
| `aurora.instances.db.x2g.large.hourly_price` | 0.377 |
| `aurora.instances.db.x2g.large.io_optimized_hourly_price` | 0.49 |
| `aurora.instances.db.x2g.xlarge.hourly_price` | 0.754 |
| `aurora.instances.db.x2g.xlarge.io_optimized_hourly_price` | 0.98 |
| `aurora.io_optimized_storage_per_gb_month` | 0.225 |
| `aurora.io_requests_per_million` | 0.2 |
| `aurora.serverless_v2_io_optimized_per_acu_hour` | 0.16 |
| `aurora.serverless_v2_per_acu_hour` | 0.12 |
| `aurora.storage_per_gb_month` | 0.1 |
| `extended_support.mysql_yr1_yr2_per_vcpu_hour` | 0.1 |
| `extended_support.mysql_yr3_per_vcpu_hour` | 0.2 |
| `extended_support.postgres_yr1_yr2_per_vcpu_hour` | 0.1 |
| `extended_support.postgres_yr3_per_vcpu_hour` | 0.2 |
| `mariadb.db.m3.2xlarge.hourly_price` | 0.74 |
| `mariadb.db.m3.large.hourly_price` | 0.185 |
| `mariadb.db.m3.medium.hourly_price` | 0.09 |
| `mariadb.db.m3.xlarge.hourly_price` | 0.37 |
| `mariadb.db.m4.10xlarge.hourly_price` | 3.502 |
| `mariadb.db.m4.16xlarge.hourly_price` | 5.6 |
| `mariadb.db.m4.2xlarge.hourly_price` | 0.7 |
| `mariadb.db.m4.4xlarge.hourly_price` | 1.401 |
| `mariadb.db.m4.large.hourly_price` | 0.175 |
| `mariadb.db.m4.xlarge.hourly_price` | 0.35 |
| `mariadb.db.m5.12xlarge.hourly_price` | 4.104 |
| `mariadb.db.m5.16xlarge.hourly_price` | 5.47 |
| `mariadb.db.m5.24xlarge.hourly_price` | 8.208 |
| `mariadb.db.m5.2xlarge.hourly_price` | 0.684 |
| `mariadb.db.m5.4xlarge.hourly_price` | 1.368 |
| `mariadb.db.m5.8xlarge.hourly_price` | 2.74 |
| `mariadb.db.m5.large.hourly_price` | 0.171 |
| `mariadb.db.m5.xlarge.hourly_price` | 0.342 |
| `mariadb.db.m5d.12xlarge.hourly_price` | 5.028 |
| `mariadb.db.m5d.16xlarge.hourly_price` | 6.705 |
| `mariadb.db.m5d.24xlarge.hourly_price` | 10.057 |
| `mariadb.db.m5d.2xlarge.hourly_price` | 0.838 |
| `mariadb.db.m5d.4xlarge.hourly_price` | 1.676 |
| `mariadb.db.m5d.8xlarge.hourly_price` | 3.352 |
| `mariadb.db.m5d.large.hourly_price` | 0.21 |
| `mariadb.db.m5d.xlarge.hourly_price` | 0.419 |
| `mariadb.db.m6g.12xlarge.hourly_price` | 3.648 |
| `mariadb.db.m6g.16xlarge.hourly_price` | 4.864 |
| `mariadb.db.m6g.2xlarge.hourly_price` | 0.608 |
| `mariadb.db.m6g.4xlarge.hourly_price` | 1.216 |
| `mariadb.db.m6g.8xlarge.hourly_price` | 2.432 |
| `mariadb.db.m6g.large.hourly_price` | 0.152 |
| `mariadb.db.m6g.xlarge.hourly_price` | 0.304 |
| `mariadb.db.m6gd.12xlarge.hourly_price` | 4.48 |
| `mariadb.db.m6gd.16xlarge.hourly_price` | 5.973 |
| `mariadb.db.m6gd.2xlarge.hourly_price` | 0.747 |
| `mariadb.db.m6gd.4xlarge.hourly_price` | 1.493 |
| `mariadb.db.m6gd.8xlarge.hourly_price` | 2.987 |
| `mariadb.db.m6gd.large.hourly_price` | 0.187 |
| `mariadb.db.m6gd.xlarge.hourly_price` | 0.373 |
| `mariadb.db.m6i.12xlarge.hourly_price` | 4.104 |
| `mariadb.db.m6i.16xlarge.hourly_price` | 5.472 |
| `mariadb.db.m6i.24xlarge.hourly_price` | 8.208 |
| `mariadb.db.m6i.2xlarge.hourly_price` | 0.684 |
| `mariadb.db.m6i.32xlarge.hourly_price` | 10.944 |
| `mariadb.db.m6i.4xlarge.hourly_price` | 1.368 |
| `mariadb.db.m6i.8xlarge.hourly_price` | 2.736 |
| `mariadb.db.m6i.large.hourly_price` | 0.171 |
| `mariadb.db.m6i.xlarge.hourly_price` | 0.342 |
| `mariadb.db.m6id.12xlarge.hourly_price` | 5.381 |
| `mariadb.db.m6id.16xlarge.hourly_price` | 7.174 |
| `mariadb.db.m6id.24xlarge.hourly_price` | 10.761 |
| `mariadb.db.m6id.2xlarge.hourly_price` | 0.897 |
| `mariadb.db.m6id.32xlarge.hourly_price` | 14.349 |
| `mariadb.db.m6id.4xlarge.hourly_price` | 1.794 |
| `mariadb.db.m6id.8xlarge.hourly_price` | 3.587 |
| `mariadb.db.m6id.large.hourly_price` | 0.224 |
| `mariadb.db.m6id.xlarge.hourly_price` | 0.448 |
| `mariadb.db.m6idn.12xlarge.hourly_price` | 7.08 |
| `mariadb.db.m6idn.16xlarge.hourly_price` | 9.44 |
| `mariadb.db.m6idn.24xlarge.hourly_price` | 14.16 |
| `mariadb.db.m6idn.2xlarge.hourly_price` | 1.18 |
| `mariadb.db.m6idn.32xlarge.hourly_price` | 18.88 |
| `mariadb.db.m6idn.4xlarge.hourly_price` | 2.36 |
| `mariadb.db.m6idn.8xlarge.hourly_price` | 4.72 |
| `mariadb.db.m6idn.large.hourly_price` | 0.295 |
| `mariadb.db.m6idn.xlarge.hourly_price` | 0.59 |
| `mariadb.db.m6in.12xlarge.hourly_price` | 6.197 |
| `mariadb.db.m6in.16xlarge.hourly_price` | 8.262 |
| `mariadb.db.m6in.24xlarge.hourly_price` | 12.394 |
| `mariadb.db.m6in.2xlarge.hourly_price` | 1.033 |
| `mariadb.db.m6in.32xlarge.hourly_price` | 16.525 |
| `mariadb.db.m6in.4xlarge.hourly_price` | 2.066 |
| `mariadb.db.m6in.8xlarge.hourly_price` | 4.131 |
| `mariadb.db.m6in.large.hourly_price` | 0.258 |
| `mariadb.db.m6in.xlarge.hourly_price` | 0.516 |
| `mariadb.db.m7g.12xlarge.hourly_price` | 4.044 |
| `mariadb.db.m7g.16xlarge.hourly_price` | 5.392 |
| `mariadb.db.m7g.2xlarge.hourly_price` | 0.674 |
| `mariadb.db.m7g.4xlarge.hourly_price` | 1.348 |
| `mariadb.db.m7g.8xlarge.hourly_price` | 2.696 |
| `mariadb.db.m7g.large.hourly_price` | 0.168 |
| `mariadb.db.m7g.xlarge.hourly_price` | 0.337 |
| `mariadb.db.m7i.12xlarge.hourly_price` | 4.272 |
| `mariadb.db.m7i.16xlarge.hourly_price` | 5.696 |
| `mariadb.db.m7i.24xlarge.hourly_price` | 8.544 |
| `mariadb.db.m7i.2xlarge.hourly_price` | 0.712 |
| `mariadb.db.m7i.48xlarge.hourly_price` | 17.088 |
| `mariadb.db.m7i.4xlarge.hourly_price` | 1.424 |
| `mariadb.db.m7i.8xlarge.hourly_price` | 2.848 |
| `mariadb.db.m7i.large.hourly_price` | 0.178 |
| `mariadb.db.m7i.xlarge.hourly_price` | 0.356 |
| `mariadb.db.m8a.12xlarge.hourly_price` | 5.1576 |
| `mariadb.db.m8a.16xlarge.hourly_price` | 6.8768 |
| `mariadb.db.m8a.24xlarge.hourly_price` | 10.3152 |
| `mariadb.db.m8a.2xlarge.hourly_price` | 0.8596 |
| `mariadb.db.m8a.48xlarge.hourly_price` | 20.6304 |
| `mariadb.db.m8a.4xlarge.hourly_price` | 1.7192 |
| `mariadb.db.m8a.8xlarge.hourly_price` | 3.4384 |
| `mariadb.db.m8a.large.hourly_price` | 0.2149 |
| `mariadb.db.m8a.xlarge.hourly_price` | 0.4298 |
| `mariadb.db.m8g.12xlarge.hourly_price` | 4.032 |
| `mariadb.db.m8g.16xlarge.hourly_price` | 5.376 |
| `mariadb.db.m8g.24xlarge.hourly_price` | 8.064 |
| `mariadb.db.m8g.2xlarge.hourly_price` | 0.672 |
| `mariadb.db.m8g.48xlarge.hourly_price` | 16.128 |
| `mariadb.db.m8g.4xlarge.hourly_price` | 1.344 |
| `mariadb.db.m8g.8xlarge.hourly_price` | 2.688 |
| `mariadb.db.m8g.large.hourly_price` | 0.168 |
| `mariadb.db.m8g.xlarge.hourly_price` | 0.336 |
| `mariadb.db.m8gd.12xlarge.hourly_price` | 4.7424 |
| `mariadb.db.m8gd.16xlarge.hourly_price` | 6.3232 |
| `mariadb.db.m8gd.24xlarge.hourly_price` | 9.4848 |
| `mariadb.db.m8gd.2xlarge.hourly_price` | 0.7904 |
| `mariadb.db.m8gd.48xlarge.hourly_price` | 18.9696 |
| `mariadb.db.m8gd.4xlarge.hourly_price` | 1.5808 |
| `mariadb.db.m8gd.8xlarge.hourly_price` | 3.1616 |
| `mariadb.db.m8gd.large.hourly_price` | 0.1976 |
| `mariadb.db.m8gd.xlarge.hourly_price` | 0.3952 |
| `mariadb.db.m9g.12xlarge.hourly_price` | 4.395 |
| `mariadb.db.m9g.16xlarge.hourly_price` | 5.86 |
| `mariadb.db.m9g.24xlarge.hourly_price` | 8.79 |
| `mariadb.db.m9g.2xlarge.hourly_price` | 0.732 |
| `mariadb.db.m9g.48xlarge.hourly_price` | 17.58 |
| `mariadb.db.m9g.4xlarge.hourly_price` | 1.465 |
| `mariadb.db.m9g.8xlarge.hourly_price` | 2.93 |
| `mariadb.db.m9g.large.hourly_price` | 0.183 |
| `mariadb.db.m9g.xlarge.hourly_price` | 0.366 |
| `mariadb.db.r3.2xlarge.hourly_price` | 0.945 |
| `mariadb.db.r3.4xlarge.hourly_price` | 1.89 |
| `mariadb.db.r3.8xlarge.hourly_price` | 3.78 |
| `mariadb.db.r3.large.hourly_price` | 0.24 |
| `mariadb.db.r3.xlarge.hourly_price` | 0.475 |
| `mariadb.db.r4.16xlarge.hourly_price` | 7.68 |
| `mariadb.db.r4.2xlarge.hourly_price` | 0.96 |
| `mariadb.db.r4.4xlarge.hourly_price` | 1.92 |
| `mariadb.db.r4.8xlarge.hourly_price` | 3.84 |
| `mariadb.db.r4.large.hourly_price` | 0.24 |
| `mariadb.db.r4.xlarge.hourly_price` | 0.48 |
| `mariadb.db.r5.12xlarge.hourly_price` | 5.76 |
| `mariadb.db.r5.16xlarge.hourly_price` | 7.68 |
| `mariadb.db.r5.24xlarge.hourly_price` | 11.52 |
| `mariadb.db.r5.2xlarge.hourly_price` | 0.96 |
| `mariadb.db.r5.4xlarge.hourly_price` | 1.92 |
| `mariadb.db.r5.8xlarge.hourly_price` | 3.84 |
| `mariadb.db.r5.large.hourly_price` | 0.24 |
| `mariadb.db.r5.xlarge.hourly_price` | 0.48 |
| `mariadb.db.r5b.12xlarge.hourly_price` | 7.104 |
| `mariadb.db.r5b.16xlarge.hourly_price` | 9.472 |
| `mariadb.db.r5b.24xlarge.hourly_price` | 14.208 |
| `mariadb.db.r5b.2xlarge.hourly_price` | 1.184 |
| `mariadb.db.r5b.4xlarge.hourly_price` | 2.368 |
| `mariadb.db.r5b.8xlarge.hourly_price` | 4.736 |
| `mariadb.db.r5b.large.hourly_price` | 0.296 |
| `mariadb.db.r5b.xlarge.hourly_price` | 0.592 |
| `mariadb.db.r5d.12xlarge.hourly_price` | 6.857 |
| `mariadb.db.r5d.16xlarge.hourly_price` | 9.143 |
| `mariadb.db.r5d.24xlarge.hourly_price` | 13.714 |
| `mariadb.db.r5d.2xlarge.hourly_price` | 1.143 |
| `mariadb.db.r5d.4xlarge.hourly_price` | 2.286 |
| `mariadb.db.r5d.8xlarge.hourly_price` | 4.571 |
| `mariadb.db.r5d.large.hourly_price` | 0.286 |
| `mariadb.db.r5d.xlarge.hourly_price` | 0.571 |
| `mariadb.db.r6g.12xlarge.hourly_price` | 5.155 |
| `mariadb.db.r6g.16xlarge.hourly_price` | 6.874 |
| `mariadb.db.r6g.2xlarge.hourly_price` | 0.859 |
| `mariadb.db.r6g.4xlarge.hourly_price` | 1.718 |
| `mariadb.db.r6g.8xlarge.hourly_price` | 3.437 |
| `mariadb.db.r6g.large.hourly_price` | 0.215 |
| `mariadb.db.r6g.xlarge.hourly_price` | 0.43 |
| `mariadb.db.r6gd.12xlarge.hourly_price` | 6.171 |
| `mariadb.db.r6gd.16xlarge.hourly_price` | 8.229 |
| `mariadb.db.r6gd.2xlarge.hourly_price` | 1.029 |
| `mariadb.db.r6gd.4xlarge.hourly_price` | 2.057 |
| `mariadb.db.r6gd.8xlarge.hourly_price` | 4.114 |
| `mariadb.db.r6gd.large.hourly_price` | 0.257 |
| `mariadb.db.r6gd.xlarge.hourly_price` | 0.514 |
| `mariadb.db.r6i.12xlarge.hourly_price` | 5.76 |
| `mariadb.db.r6i.16xlarge.hourly_price` | 7.68 |
| `mariadb.db.r6i.24xlarge.hourly_price` | 11.52 |
| `mariadb.db.r6i.2xlarge.hourly_price` | 0.96 |
| `mariadb.db.r6i.32xlarge.hourly_price` | 15.36 |
| `mariadb.db.r6i.4xlarge.hourly_price` | 1.92 |
| `mariadb.db.r6i.8xlarge.hourly_price` | 3.84 |
| `mariadb.db.r6i.large.hourly_price` | 0.24 |
| `mariadb.db.r6i.xlarge.hourly_price` | 0.48 |
| `mariadb.db.r6id.12xlarge.hourly_price` | 7.157 |
| `mariadb.db.r6id.16xlarge.hourly_price` | 9.543 |
| `mariadb.db.r6id.24xlarge.hourly_price` | 14.314 |
| `mariadb.db.r6id.2xlarge.hourly_price` | 1.193 |
| `mariadb.db.r6id.32xlarge.hourly_price` | 19.086 |
| `mariadb.db.r6id.4xlarge.hourly_price` | 2.386 |
| `mariadb.db.r6id.8xlarge.hourly_price` | 4.771 |
| `mariadb.db.r6id.large.hourly_price` | 0.298 |
| `mariadb.db.r6id.xlarge.hourly_price` | 0.596 |
| `mariadb.db.r6idn.12xlarge.hourly_price` | 9.304 |
| `mariadb.db.r6idn.16xlarge.hourly_price` | 12.405 |
| `mariadb.db.r6idn.24xlarge.hourly_price` | 18.608 |
| `mariadb.db.r6idn.2xlarge.hourly_price` | 1.551 |
| `mariadb.db.r6idn.32xlarge.hourly_price` | 24.81 |
| `mariadb.db.r6idn.4xlarge.hourly_price` | 3.101 |
| `mariadb.db.r6idn.8xlarge.hourly_price` | 6.203 |
| `mariadb.db.r6idn.large.hourly_price` | 0.388 |
| `mariadb.db.r6idn.xlarge.hourly_price` | 0.775 |
| `mariadb.db.r6in.12xlarge.hourly_price` | 8.302 |
| `mariadb.db.r6in.16xlarge.hourly_price` | 11.069 |
| `mariadb.db.r6in.24xlarge.hourly_price` | 16.603 |
| `mariadb.db.r6in.2xlarge.hourly_price` | 1.384 |
| `mariadb.db.r6in.32xlarge.hourly_price` | 22.138 |
| `mariadb.db.r6in.4xlarge.hourly_price` | 2.767 |
| `mariadb.db.r6in.8xlarge.hourly_price` | 5.534 |
| `mariadb.db.r6in.large.hourly_price` | 0.346 |
| `mariadb.db.r6in.xlarge.hourly_price` | 0.692 |
| `mariadb.db.r7g.12xlarge.hourly_price` | 5.738 |
| `mariadb.db.r7g.16xlarge.hourly_price` | 7.65 |
| `mariadb.db.r7g.2xlarge.hourly_price` | 0.956 |
| `mariadb.db.r7g.4xlarge.hourly_price` | 1.913 |
| `mariadb.db.r7g.8xlarge.hourly_price` | 3.825 |
| `mariadb.db.r7g.large.hourly_price` | 0.239 |
| `mariadb.db.r7g.xlarge.hourly_price` | 0.478 |
| `mariadb.db.r7i.12xlarge.hourly_price` | 6 |
| `mariadb.db.r7i.16xlarge.hourly_price` | 8 |
| `mariadb.db.r7i.24xlarge.hourly_price` | 12 |
| `mariadb.db.r7i.2xlarge.hourly_price` | 1 |
| `mariadb.db.r7i.48xlarge.hourly_price` | 24 |
| `mariadb.db.r7i.4xlarge.hourly_price` | 2 |
| `mariadb.db.r7i.8xlarge.hourly_price` | 4 |
| `mariadb.db.r7i.large.hourly_price` | 0.25 |
| `mariadb.db.r7i.xlarge.hourly_price` | 0.5 |
| `mariadb.db.r8a.12xlarge.hourly_price` | 7.2456 |
| `mariadb.db.r8a.16xlarge.hourly_price` | 9.6608 |
| `mariadb.db.r8a.24xlarge.hourly_price` | 14.4912 |
| `mariadb.db.r8a.2xlarge.hourly_price` | 1.2076 |
| `mariadb.db.r8a.48xlarge.hourly_price` | 28.9824 |
| `mariadb.db.r8a.4xlarge.hourly_price` | 2.4152 |
| `mariadb.db.r8a.8xlarge.hourly_price` | 4.8304 |
| `mariadb.db.r8a.large.hourly_price` | 0.3019 |
| `mariadb.db.r8a.xlarge.hourly_price` | 0.6038 |
| `mariadb.db.r8g.12xlarge.hourly_price` | 5.736 |
| `mariadb.db.r8g.16xlarge.hourly_price` | 7.648 |
| `mariadb.db.r8g.24xlarge.hourly_price` | 11.472 |
| `mariadb.db.r8g.2xlarge.hourly_price` | 0.956 |
| `mariadb.db.r8g.48xlarge.hourly_price` | 22.944 |
| `mariadb.db.r8g.4xlarge.hourly_price` | 1.912 |
| `mariadb.db.r8g.8xlarge.hourly_price` | 3.824 |
| `mariadb.db.r8g.large.hourly_price` | 0.239 |
| `mariadb.db.r8g.xlarge.hourly_price` | 0.478 |
| `mariadb.db.r8gd.12xlarge.hourly_price` | 6.552 |
| `mariadb.db.r8gd.16xlarge.hourly_price` | 8.736 |
| `mariadb.db.r8gd.24xlarge.hourly_price` | 13.104 |
| `mariadb.db.r8gd.2xlarge.hourly_price` | 1.092 |
| `mariadb.db.r8gd.48xlarge.hourly_price` | 26.208 |
| `mariadb.db.r8gd.4xlarge.hourly_price` | 2.184 |
| `mariadb.db.r8gd.8xlarge.hourly_price` | 4.368 |
| `mariadb.db.r8gd.large.hourly_price` | 0.273 |
| `mariadb.db.r8gd.xlarge.hourly_price` | 0.546 |
| `mariadb.db.r9g.12xlarge.hourly_price` | 5.7648 |
| `mariadb.db.r9g.16xlarge.hourly_price` | 7.6864 |
| `mariadb.db.r9g.24xlarge.hourly_price` | 11.5296 |
| `mariadb.db.r9g.2xlarge.hourly_price` | 0.9608 |
| `mariadb.db.r9g.48xlarge.hourly_price` | 23.0592 |
| `mariadb.db.r9g.4xlarge.hourly_price` | 1.9216 |
| `mariadb.db.r9g.8xlarge.hourly_price` | 3.8432 |
| `mariadb.db.r9g.large.hourly_price` | 0.2402 |
| `mariadb.db.r9g.xlarge.hourly_price` | 0.4804 |
| `mariadb.db.t2.2xlarge.hourly_price` | 0.544 |
| `mariadb.db.t2.large.hourly_price` | 0.136 |
| `mariadb.db.t2.medium.hourly_price` | 0.068 |
| `mariadb.db.t2.micro.hourly_price` | 0.017 |
| `mariadb.db.t2.small.hourly_price` | 0.034 |
| `mariadb.db.t2.xlarge.hourly_price` | 0.272 |
| `mariadb.db.t3.2xlarge.hourly_price` | 0.544 |
| `mariadb.db.t3.large.hourly_price` | 0.136 |
| `mariadb.db.t3.medium.hourly_price` | 0.068 |
| `mariadb.db.t3.micro.hourly_price` | 0.017 |
| `mariadb.db.t3.small.hourly_price` | 0.034 |
| `mariadb.db.t3.xlarge.hourly_price` | 0.272 |
| `mariadb.db.t4g.2xlarge.hourly_price` | 0.517 |
| `mariadb.db.t4g.large.hourly_price` | 0.129 |
| `mariadb.db.t4g.medium.hourly_price` | 0.065 |
| `mariadb.db.t4g.micro.hourly_price` | 0.016 |
| `mariadb.db.t4g.small.hourly_price` | 0.032 |
| `mariadb.db.t4g.xlarge.hourly_price` | 0.258 |
| `mariadb.db.x2g.12xlarge.hourly_price` | 7.824 |
| `mariadb.db.x2g.16xlarge.hourly_price` | 10.432 |
| `mariadb.db.x2g.2xlarge.hourly_price` | 1.304 |
| `mariadb.db.x2g.4xlarge.hourly_price` | 2.608 |
| `mariadb.db.x2g.8xlarge.hourly_price` | 5.216 |
| `mariadb.db.x2g.large.hourly_price` | 0.326 |
| `mariadb.db.x2g.xlarge.hourly_price` | 0.652 |
| `mariadb.db.x2iedn.16xlarge.hourly_price` | 30.432 |
| `mariadb.db.x2iedn.24xlarge.hourly_price` | 45.648 |
| `mariadb.db.x2iedn.2xlarge.hourly_price` | 3.804 |
| `mariadb.db.x2iedn.32xlarge.hourly_price` | 60.864 |
| `mariadb.db.x2iedn.4xlarge.hourly_price` | 7.608 |
| `mariadb.db.x2iedn.8xlarge.hourly_price` | 15.216 |
| `mariadb.db.x2iedn.xlarge.hourly_price` | 1.902 |
| `mysql.db.m1.large.hourly_price` | 0.23 |
| `mysql.db.m1.medium.hourly_price` | 0.115 |
| `mysql.db.m1.small.hourly_price` | 0.055 |
| `mysql.db.m1.xlarge.hourly_price` | 0.465 |
| `mysql.db.m2.2xlarge.hourly_price` | 0.66 |
| `mysql.db.m2.4xlarge.hourly_price` | 1.32 |
| `mysql.db.m2.xlarge.hourly_price` | 0.33 |
| `mysql.db.m3.2xlarge.hourly_price` | 0.74 |
| `mysql.db.m3.large.hourly_price` | 0.185 |
| `mysql.db.m3.medium.hourly_price` | 0.09 |
| `mysql.db.m3.xlarge.hourly_price` | 0.37 |
| `mysql.db.m4.10xlarge.hourly_price` | 3.502 |
| `mysql.db.m4.16xlarge.hourly_price` | 5.6 |
| `mysql.db.m4.2xlarge.hourly_price` | 0.7 |
| `mysql.db.m4.4xlarge.hourly_price` | 1.401 |
| `mysql.db.m4.large.hourly_price` | 0.175 |
| `mysql.db.m4.xlarge.hourly_price` | 0.35 |
| `mysql.db.m5.12xlarge.hourly_price` | 4.104 |
| `mysql.db.m5.16xlarge.hourly_price` | 5.47 |
| `mysql.db.m5.24xlarge.hourly_price` | 8.208 |
| `mysql.db.m5.2xlarge.hourly_price` | 0.684 |
| `mysql.db.m5.4xlarge.hourly_price` | 1.368 |
| `mysql.db.m5.8xlarge.hourly_price` | 2.74 |
| `mysql.db.m5.large.hourly_price` | 0.171 |
| `mysql.db.m5.xlarge.hourly_price` | 0.342 |
| `mysql.db.m5d.12xlarge.hourly_price` | 5.028 |
| `mysql.db.m5d.16xlarge.hourly_price` | 6.705 |
| `mysql.db.m5d.24xlarge.hourly_price` | 10.057 |
| `mysql.db.m5d.2xlarge.hourly_price` | 0.838 |
| `mysql.db.m5d.4xlarge.hourly_price` | 1.676 |
| `mysql.db.m5d.8xlarge.hourly_price` | 3.352 |
| `mysql.db.m5d.large.hourly_price` | 0.21 |
| `mysql.db.m5d.xlarge.hourly_price` | 0.419 |
| `mysql.db.m6g.12xlarge.hourly_price` | 3.648 |
| `mysql.db.m6g.16xlarge.hourly_price` | 4.864 |
| `mysql.db.m6g.2xlarge.hourly_price` | 0.608 |
| `mysql.db.m6g.4xlarge.hourly_price` | 1.216 |
| `mysql.db.m6g.8xlarge.hourly_price` | 2.432 |
| `mysql.db.m6g.large.hourly_price` | 0.152 |
| `mysql.db.m6g.xlarge.hourly_price` | 0.304 |
| `mysql.db.m6gd.12xlarge.hourly_price` | 4.48 |
| `mysql.db.m6gd.16xlarge.hourly_price` | 5.973 |
| `mysql.db.m6gd.2xlarge.hourly_price` | 0.747 |
| `mysql.db.m6gd.4xlarge.hourly_price` | 1.493 |
| `mysql.db.m6gd.8xlarge.hourly_price` | 2.987 |
| `mysql.db.m6gd.large.hourly_price` | 0.187 |
| `mysql.db.m6gd.xlarge.hourly_price` | 0.373 |
| `mysql.db.m6i.12xlarge.hourly_price` | 4.104 |
| `mysql.db.m6i.16xlarge.hourly_price` | 5.472 |
| `mysql.db.m6i.24xlarge.hourly_price` | 8.208 |
| `mysql.db.m6i.2xlarge.hourly_price` | 0.684 |
| `mysql.db.m6i.32xlarge.hourly_price` | 10.944 |
| `mysql.db.m6i.4xlarge.hourly_price` | 1.368 |
| `mysql.db.m6i.8xlarge.hourly_price` | 2.736 |
| `mysql.db.m6i.large.hourly_price` | 0.171 |
| `mysql.db.m6i.xlarge.hourly_price` | 0.342 |
| `mysql.db.m6id.12xlarge.hourly_price` | 5.381 |
| `mysql.db.m6id.16xlarge.hourly_price` | 7.174 |
| `mysql.db.m6id.24xlarge.hourly_price` | 10.761 |
| `mysql.db.m6id.2xlarge.hourly_price` | 0.897 |
| `mysql.db.m6id.32xlarge.hourly_price` | 14.349 |
| `mysql.db.m6id.4xlarge.hourly_price` | 1.794 |
| `mysql.db.m6id.8xlarge.hourly_price` | 3.587 |
| `mysql.db.m6id.large.hourly_price` | 0.224 |
| `mysql.db.m6id.xlarge.hourly_price` | 0.448 |
| `mysql.db.m6idn.12xlarge.hourly_price` | 7.08 |
| `mysql.db.m6idn.16xlarge.hourly_price` | 9.44 |
| `mysql.db.m6idn.24xlarge.hourly_price` | 14.16 |
| `mysql.db.m6idn.2xlarge.hourly_price` | 1.18 |
| `mysql.db.m6idn.32xlarge.hourly_price` | 18.88 |
| `mysql.db.m6idn.4xlarge.hourly_price` | 2.36 |
| `mysql.db.m6idn.8xlarge.hourly_price` | 4.72 |
| `mysql.db.m6idn.large.hourly_price` | 0.295 |
| `mysql.db.m6idn.xlarge.hourly_price` | 0.59 |
| `mysql.db.m6in.12xlarge.hourly_price` | 6.197 |
| `mysql.db.m6in.16xlarge.hourly_price` | 8.262 |
| `mysql.db.m6in.24xlarge.hourly_price` | 12.394 |
| `mysql.db.m6in.2xlarge.hourly_price` | 1.033 |
| `mysql.db.m6in.32xlarge.hourly_price` | 16.525 |
| `mysql.db.m6in.4xlarge.hourly_price` | 2.066 |
| `mysql.db.m6in.8xlarge.hourly_price` | 4.131 |
| `mysql.db.m6in.large.hourly_price` | 0.258 |
| `mysql.db.m6in.xlarge.hourly_price` | 0.516 |
| `mysql.db.m7g.12xlarge.hourly_price` | 4.044 |
| `mysql.db.m7g.16xlarge.hourly_price` | 5.392 |
| `mysql.db.m7g.2xlarge.hourly_price` | 0.674 |
| `mysql.db.m7g.4xlarge.hourly_price` | 1.348 |
| `mysql.db.m7g.8xlarge.hourly_price` | 2.696 |
| `mysql.db.m7g.large.hourly_price` | 0.168 |
| `mysql.db.m7g.xlarge.hourly_price` | 0.337 |
| `mysql.db.m7i.12xlarge.hourly_price` | 4.272 |
| `mysql.db.m7i.16xlarge.hourly_price` | 5.696 |
| `mysql.db.m7i.24xlarge.hourly_price` | 8.544 |
| `mysql.db.m7i.2xlarge.hourly_price` | 0.712 |
| `mysql.db.m7i.48xlarge.hourly_price` | 17.088 |
| `mysql.db.m7i.4xlarge.hourly_price` | 1.424 |
| `mysql.db.m7i.8xlarge.hourly_price` | 2.848 |
| `mysql.db.m7i.large.hourly_price` | 0.178 |
| `mysql.db.m7i.xlarge.hourly_price` | 0.356 |
| `mysql.db.m8a.12xlarge.hourly_price` | 5.1576 |
| `mysql.db.m8a.16xlarge.hourly_price` | 6.8768 |
| `mysql.db.m8a.24xlarge.hourly_price` | 10.3152 |
| `mysql.db.m8a.2xlarge.hourly_price` | 0.8596 |
| `mysql.db.m8a.48xlarge.hourly_price` | 20.6304 |
| `mysql.db.m8a.4xlarge.hourly_price` | 1.7192 |
| `mysql.db.m8a.8xlarge.hourly_price` | 3.4384 |
| `mysql.db.m8a.large.hourly_price` | 0.2149 |
| `mysql.db.m8a.xlarge.hourly_price` | 0.4298 |
| `mysql.db.m8g.12xlarge.hourly_price` | 4.032 |
| `mysql.db.m8g.16xlarge.hourly_price` | 5.376 |
| `mysql.db.m8g.24xlarge.hourly_price` | 8.064 |
| `mysql.db.m8g.2xlarge.hourly_price` | 0.672 |
| `mysql.db.m8g.48xlarge.hourly_price` | 16.128 |
| `mysql.db.m8g.4xlarge.hourly_price` | 1.344 |
| `mysql.db.m8g.8xlarge.hourly_price` | 2.688 |
| `mysql.db.m8g.large.hourly_price` | 0.168 |
| `mysql.db.m8g.xlarge.hourly_price` | 0.336 |
| `mysql.db.m8gd.12xlarge.hourly_price` | 4.7424 |
| `mysql.db.m8gd.16xlarge.hourly_price` | 6.3232 |
| `mysql.db.m8gd.24xlarge.hourly_price` | 9.4848 |
| `mysql.db.m8gd.2xlarge.hourly_price` | 0.7904 |
| `mysql.db.m8gd.48xlarge.hourly_price` | 18.9696 |
| `mysql.db.m8gd.4xlarge.hourly_price` | 1.5808 |
| `mysql.db.m8gd.8xlarge.hourly_price` | 3.1616 |
| `mysql.db.m8gd.large.hourly_price` | 0.1976 |
| `mysql.db.m8gd.xlarge.hourly_price` | 0.3952 |
| `mysql.db.m9g.12xlarge.hourly_price` | 4.395 |
| `mysql.db.m9g.16xlarge.hourly_price` | 5.86 |
| `mysql.db.m9g.24xlarge.hourly_price` | 8.79 |
| `mysql.db.m9g.2xlarge.hourly_price` | 0.732 |
| `mysql.db.m9g.48xlarge.hourly_price` | 17.58 |
| `mysql.db.m9g.4xlarge.hourly_price` | 1.465 |
| `mysql.db.m9g.8xlarge.hourly_price` | 2.93 |
| `mysql.db.m9g.large.hourly_price` | 0.183 |
| `mysql.db.m9g.xlarge.hourly_price` | 0.366 |
| `mysql.db.r3.2xlarge.hourly_price` | 0.945 |
| `mysql.db.r3.4xlarge.hourly_price` | 1.89 |
| `mysql.db.r3.8xlarge.hourly_price` | 3.78 |
| `mysql.db.r3.large.hourly_price` | 0.24 |
| `mysql.db.r3.xlarge.hourly_price` | 0.475 |
| `mysql.db.r4.16xlarge.hourly_price` | 7.68 |
| `mysql.db.r4.2xlarge.hourly_price` | 0.96 |
| `mysql.db.r4.4xlarge.hourly_price` | 1.92 |
| `mysql.db.r4.8xlarge.hourly_price` | 3.84 |
| `mysql.db.r4.large.hourly_price` | 0.24 |
| `mysql.db.r4.xlarge.hourly_price` | 0.48 |
| `mysql.db.r5.12xlarge.hourly_price` | 5.76 |
| `mysql.db.r5.16xlarge.hourly_price` | 7.68 |
| `mysql.db.r5.24xlarge.hourly_price` | 11.52 |
| `mysql.db.r5.2xlarge.hourly_price` | 0.96 |
| `mysql.db.r5.4xlarge.hourly_price` | 1.92 |
| `mysql.db.r5.8xlarge.hourly_price` | 3.84 |
| `mysql.db.r5.large.hourly_price` | 0.24 |
| `mysql.db.r5.xlarge.hourly_price` | 0.48 |
| `mysql.db.r5b.12xlarge.hourly_price` | 7.104 |
| `mysql.db.r5b.16xlarge.hourly_price` | 9.472 |
| `mysql.db.r5b.24xlarge.hourly_price` | 14.208 |
| `mysql.db.r5b.2xlarge.hourly_price` | 1.184 |
| `mysql.db.r5b.4xlarge.hourly_price` | 2.368 |
| `mysql.db.r5b.8xlarge.hourly_price` | 4.736 |
| `mysql.db.r5b.large.hourly_price` | 0.296 |
| `mysql.db.r5b.xlarge.hourly_price` | 0.592 |
| `mysql.db.r5d.12xlarge.hourly_price` | 6.857 |
| `mysql.db.r5d.16xlarge.hourly_price` | 9.143 |
| `mysql.db.r5d.24xlarge.hourly_price` | 13.714 |
| `mysql.db.r5d.2xlarge.hourly_price` | 1.143 |
| `mysql.db.r5d.4xlarge.hourly_price` | 2.286 |
| `mysql.db.r5d.8xlarge.hourly_price` | 4.571 |
| `mysql.db.r5d.large.hourly_price` | 0.286 |
| `mysql.db.r5d.xlarge.hourly_price` | 0.571 |
| `mysql.db.r6g.12xlarge.hourly_price` | 5.155 |
| `mysql.db.r6g.16xlarge.hourly_price` | 6.874 |
| `mysql.db.r6g.2xlarge.hourly_price` | 0.859 |
| `mysql.db.r6g.4xlarge.hourly_price` | 1.718 |
| `mysql.db.r6g.8xlarge.hourly_price` | 3.437 |
| `mysql.db.r6g.large.hourly_price` | 0.215 |
| `mysql.db.r6g.xlarge.hourly_price` | 0.43 |
| `mysql.db.r6gd.12xlarge.hourly_price` | 6.171 |
| `mysql.db.r6gd.16xlarge.hourly_price` | 8.229 |
| `mysql.db.r6gd.2xlarge.hourly_price` | 1.029 |
| `mysql.db.r6gd.4xlarge.hourly_price` | 2.057 |
| `mysql.db.r6gd.8xlarge.hourly_price` | 4.114 |
| `mysql.db.r6gd.large.hourly_price` | 0.257 |
| `mysql.db.r6gd.xlarge.hourly_price` | 0.514 |
| `mysql.db.r6i.12xlarge.hourly_price` | 5.76 |
| `mysql.db.r6i.16xlarge.hourly_price` | 7.68 |
| `mysql.db.r6i.24xlarge.hourly_price` | 11.52 |
| `mysql.db.r6i.2xlarge.hourly_price` | 0.96 |
| `mysql.db.r6i.32xlarge.hourly_price` | 15.36 |
| `mysql.db.r6i.4xlarge.hourly_price` | 1.92 |
| `mysql.db.r6i.8xlarge.hourly_price` | 3.84 |
| `mysql.db.r6i.large.hourly_price` | 0.24 |
| `mysql.db.r6i.xlarge.hourly_price` | 0.48 |
| `mysql.db.r6id.12xlarge.hourly_price` | 7.157 |
| `mysql.db.r6id.16xlarge.hourly_price` | 9.543 |
| `mysql.db.r6id.24xlarge.hourly_price` | 14.314 |
| `mysql.db.r6id.2xlarge.hourly_price` | 1.193 |
| `mysql.db.r6id.32xlarge.hourly_price` | 19.086 |
| `mysql.db.r6id.4xlarge.hourly_price` | 2.386 |
| `mysql.db.r6id.8xlarge.hourly_price` | 4.771 |
| `mysql.db.r6id.large.hourly_price` | 0.298 |
| `mysql.db.r6id.xlarge.hourly_price` | 0.596 |
| `mysql.db.r6idn.12xlarge.hourly_price` | 9.304 |
| `mysql.db.r6idn.16xlarge.hourly_price` | 12.405 |
| `mysql.db.r6idn.24xlarge.hourly_price` | 18.608 |
| `mysql.db.r6idn.2xlarge.hourly_price` | 1.551 |
| `mysql.db.r6idn.32xlarge.hourly_price` | 24.81 |
| `mysql.db.r6idn.4xlarge.hourly_price` | 3.101 |
| `mysql.db.r6idn.8xlarge.hourly_price` | 6.203 |
| `mysql.db.r6idn.large.hourly_price` | 0.388 |
| `mysql.db.r6idn.xlarge.hourly_price` | 0.775 |
| `mysql.db.r6in.12xlarge.hourly_price` | 8.302 |
| `mysql.db.r6in.16xlarge.hourly_price` | 11.069 |
| `mysql.db.r6in.24xlarge.hourly_price` | 16.603 |
| `mysql.db.r6in.2xlarge.hourly_price` | 1.384 |
| `mysql.db.r6in.32xlarge.hourly_price` | 22.138 |
| `mysql.db.r6in.4xlarge.hourly_price` | 2.767 |
| `mysql.db.r6in.8xlarge.hourly_price` | 5.534 |
| `mysql.db.r6in.large.hourly_price` | 0.346 |
| `mysql.db.r6in.xlarge.hourly_price` | 0.692 |
| `mysql.db.r7g.12xlarge.hourly_price` | 5.738 |
| `mysql.db.r7g.16xlarge.hourly_price` | 7.65 |
| `mysql.db.r7g.2xlarge.hourly_price` | 0.956 |
| `mysql.db.r7g.4xlarge.hourly_price` | 1.913 |
| `mysql.db.r7g.8xlarge.hourly_price` | 3.825 |
| `mysql.db.r7g.large.hourly_price` | 0.239 |
| `mysql.db.r7g.xlarge.hourly_price` | 0.478 |
| `mysql.db.r7i.12xlarge.hourly_price` | 6 |
| `mysql.db.r7i.16xlarge.hourly_price` | 8 |
| `mysql.db.r7i.24xlarge.hourly_price` | 12 |
| `mysql.db.r7i.2xlarge.hourly_price` | 1 |
| `mysql.db.r7i.48xlarge.hourly_price` | 24 |
| `mysql.db.r7i.4xlarge.hourly_price` | 2 |
| `mysql.db.r7i.8xlarge.hourly_price` | 4 |
| `mysql.db.r7i.large.hourly_price` | 0.25 |
| `mysql.db.r7i.xlarge.hourly_price` | 0.5 |
| `mysql.db.r8a.12xlarge.hourly_price` | 7.2456 |
| `mysql.db.r8a.16xlarge.hourly_price` | 9.6608 |
| `mysql.db.r8a.24xlarge.hourly_price` | 14.4912 |
| `mysql.db.r8a.2xlarge.hourly_price` | 1.2076 |
| `mysql.db.r8a.48xlarge.hourly_price` | 28.9824 |
| `mysql.db.r8a.4xlarge.hourly_price` | 2.4152 |
| `mysql.db.r8a.8xlarge.hourly_price` | 4.8304 |
| `mysql.db.r8a.large.hourly_price` | 0.3019 |
| `mysql.db.r8a.xlarge.hourly_price` | 0.6038 |
| `mysql.db.r8g.12xlarge.hourly_price` | 5.736 |
| `mysql.db.r8g.16xlarge.hourly_price` | 7.648 |
| `mysql.db.r8g.24xlarge.hourly_price` | 11.472 |
| `mysql.db.r8g.2xlarge.hourly_price` | 0.956 |
| `mysql.db.r8g.48xlarge.hourly_price` | 22.944 |
| `mysql.db.r8g.4xlarge.hourly_price` | 1.912 |
| `mysql.db.r8g.8xlarge.hourly_price` | 3.824 |
| `mysql.db.r8g.large.hourly_price` | 0.239 |
| `mysql.db.r8g.xlarge.hourly_price` | 0.478 |
| `mysql.db.r8gd.12xlarge.hourly_price` | 6.552 |
| `mysql.db.r8gd.16xlarge.hourly_price` | 8.736 |
| `mysql.db.r8gd.24xlarge.hourly_price` | 13.104 |
| `mysql.db.r8gd.2xlarge.hourly_price` | 1.092 |
| `mysql.db.r8gd.48xlarge.hourly_price` | 26.208 |
| `mysql.db.r8gd.4xlarge.hourly_price` | 2.184 |
| `mysql.db.r8gd.8xlarge.hourly_price` | 4.368 |
| `mysql.db.r8gd.large.hourly_price` | 0.273 |
| `mysql.db.r8gd.xlarge.hourly_price` | 0.546 |
| `mysql.db.r9g.12xlarge.hourly_price` | 5.7648 |
| `mysql.db.r9g.16xlarge.hourly_price` | 7.6864 |
| `mysql.db.r9g.24xlarge.hourly_price` | 11.5296 |
| `mysql.db.r9g.2xlarge.hourly_price` | 0.9608 |
| `mysql.db.r9g.48xlarge.hourly_price` | 23.0592 |
| `mysql.db.r9g.4xlarge.hourly_price` | 1.9216 |
| `mysql.db.r9g.8xlarge.hourly_price` | 3.8432 |
| `mysql.db.r9g.large.hourly_price` | 0.2402 |
| `mysql.db.r9g.xlarge.hourly_price` | 0.4804 |
| `mysql.db.t1.micro.hourly_price` | 0.025 |
| `mysql.db.t2.2xlarge.hourly_price` | 0.544 |
| `mysql.db.t2.large.hourly_price` | 0.136 |
| `mysql.db.t2.medium.hourly_price` | 0.068 |
| `mysql.db.t2.micro.hourly_price` | 0.017 |
| `mysql.db.t2.small.hourly_price` | 0.034 |
| `mysql.db.t2.xlarge.hourly_price` | 0.272 |
| `mysql.db.t3.2xlarge.hourly_price` | 0.544 |
| `mysql.db.t3.large.hourly_price` | 0.136 |
| `mysql.db.t3.medium.hourly_price` | 0.068 |
| `mysql.db.t3.micro.hourly_price` | 0.017 |
| `mysql.db.t3.small.hourly_price` | 0.034 |
| `mysql.db.t3.xlarge.hourly_price` | 0.272 |
| `mysql.db.t4g.2xlarge.hourly_price` | 0.517 |
| `mysql.db.t4g.large.hourly_price` | 0.129 |
| `mysql.db.t4g.medium.hourly_price` | 0.065 |
| `mysql.db.t4g.micro.hourly_price` | 0.016 |
| `mysql.db.t4g.small.hourly_price` | 0.032 |
| `mysql.db.t4g.xlarge.hourly_price` | 0.258 |
| `mysql.db.x2g.12xlarge.hourly_price` | 7.824 |
| `mysql.db.x2g.16xlarge.hourly_price` | 10.432 |
| `mysql.db.x2g.2xlarge.hourly_price` | 1.304 |
| `mysql.db.x2g.4xlarge.hourly_price` | 2.608 |
| `mysql.db.x2g.8xlarge.hourly_price` | 5.216 |
| `mysql.db.x2g.large.hourly_price` | 0.326 |
| `mysql.db.x2g.xlarge.hourly_price` | 0.652 |
| `mysql.db.x2iedn.16xlarge.hourly_price` | 30.432 |
| `mysql.db.x2iedn.24xlarge.hourly_price` | 45.648 |
| `mysql.db.x2iedn.2xlarge.hourly_price` | 3.804 |
| `mysql.db.x2iedn.32xlarge.hourly_price` | 60.864 |
| `mysql.db.x2iedn.4xlarge.hourly_price` | 7.608 |
| `mysql.db.x2iedn.8xlarge.hourly_price` | 15.216 |
| `mysql.db.x2iedn.xlarge.hourly_price` | 1.902 |
| `oracle-ee.db.m3.2xlarge.hourly_price` | 0.74 |
| `oracle-ee.db.m3.large.hourly_price` | 0.185 |
| `oracle-ee.db.m3.medium.hourly_price` | 0.09 |
| `oracle-ee.db.m3.xlarge.hourly_price` | 0.37 |
| `oracle-ee.db.m4.10xlarge.hourly_price` | 3.502 |
| `oracle-ee.db.m4.16xlarge.hourly_price` | 5.6064 |
| `oracle-ee.db.m4.2xlarge.hourly_price` | 0.7 |
| `oracle-ee.db.m4.4xlarge.hourly_price` | 1.401 |
| `oracle-ee.db.m4.large.hourly_price` | 0.175 |
| `oracle-ee.db.m4.xlarge.hourly_price` | 0.35 |
| `oracle-ee.db.m5.12xlarge.hourly_price` | 4.104 |
| `oracle-ee.db.m5.16xlarge.hourly_price` | 5.472 |
| `oracle-ee.db.m5.24xlarge.hourly_price` | 8.208 |
| `oracle-ee.db.m5.2xlarge.hourly_price` | 0.684 |
| `oracle-ee.db.m5.4xlarge.hourly_price` | 1.368 |
| `oracle-ee.db.m5.8xlarge.hourly_price` | 2.736 |
| `oracle-ee.db.m5.large.hourly_price` | 0.171 |
| `oracle-ee.db.m5.xlarge.hourly_price` | 0.342 |
| `oracle-ee.db.m5d.12xlarge.hourly_price` | 4.83 |
| `oracle-ee.db.m5d.16xlarge.hourly_price` | 6.441 |
| `oracle-ee.db.m5d.24xlarge.hourly_price` | 9.661 |
| `oracle-ee.db.m5d.2xlarge.hourly_price` | 0.805 |
| `oracle-ee.db.m5d.4xlarge.hourly_price` | 1.61 |
| `oracle-ee.db.m5d.8xlarge.hourly_price` | 3.22 |
| `oracle-ee.db.m5d.large.hourly_price` | 0.201 |
| `oracle-ee.db.m5d.xlarge.hourly_price` | 0.403 |
| `oracle-ee.db.m6i.12xlarge.hourly_price` | 4.104 |
| `oracle-ee.db.m6i.16xlarge.hourly_price` | 5.472 |
| `oracle-ee.db.m6i.24xlarge.hourly_price` | 8.208 |
| `oracle-ee.db.m6i.2xlarge.hourly_price` | 0.684 |
| `oracle-ee.db.m6i.32xlarge.hourly_price` | 10.944 |
| `oracle-ee.db.m6i.4xlarge.hourly_price` | 1.368 |
| `oracle-ee.db.m6i.8xlarge.hourly_price` | 2.736 |
| `oracle-ee.db.m6i.large.hourly_price` | 0.171 |
| `oracle-ee.db.m6i.metal.hourly_price` | 8.208 |
| `oracle-ee.db.m6i.xlarge.hourly_price` | 0.342 |
| `oracle-ee.db.m6id.12xlarge.hourly_price` | 5.376 |
| `oracle-ee.db.m6id.16xlarge.hourly_price` | 7.168 |
| `oracle-ee.db.m6id.24xlarge.hourly_price` | 10.752 |
| `oracle-ee.db.m6id.2xlarge.hourly_price` | 0.896 |
| `oracle-ee.db.m6id.32xlarge.hourly_price` | 14.336 |
| `oracle-ee.db.m6id.4xlarge.hourly_price` | 1.792 |
| `oracle-ee.db.m6id.8xlarge.hourly_price` | 3.584 |
| `oracle-ee.db.m6id.large.hourly_price` | 0.224 |
| `oracle-ee.db.m6id.metal.hourly_price` | 10.752 |
| `oracle-ee.db.m6id.xlarge.hourly_price` | 0.448 |
| `oracle-ee.db.m6in.12xlarge.hourly_price` | 6.192 |
| `oracle-ee.db.m6in.16xlarge.hourly_price` | 8.256 |
| `oracle-ee.db.m6in.24xlarge.hourly_price` | 12.384 |
| `oracle-ee.db.m6in.2xlarge.hourly_price` | 1.032 |
| `oracle-ee.db.m6in.32xlarge.hourly_price` | 16.512 |
| `oracle-ee.db.m6in.4xlarge.hourly_price` | 2.064 |
| `oracle-ee.db.m6in.8xlarge.hourly_price` | 4.128 |
| `oracle-ee.db.m6in.large.hourly_price` | 0.258 |
| `oracle-ee.db.m6in.metal.hourly_price` | 12.384 |
| `oracle-ee.db.m6in.xlarge.hourly_price` | 0.516 |
| `oracle-ee.db.m7i.12xlarge.hourly_price` | 4.272 |
| `oracle-ee.db.m7i.16xlarge.hourly_price` | 5.696 |
| `oracle-ee.db.m7i.24xlarge.hourly_price` | 8.544 |
| `oracle-ee.db.m7i.2xlarge.hourly_price` | 0.712 |
| `oracle-ee.db.m7i.48xlarge.hourly_price` | 17.088 |
| `oracle-ee.db.m7i.4xlarge.hourly_price` | 1.424 |
| `oracle-ee.db.m7i.8xlarge.hourly_price` | 2.848 |
| `oracle-ee.db.m7i.large.hourly_price` | 0.178 |
| `oracle-ee.db.m7i.metal-24xl.hourly_price` | 6.408 |
| `oracle-ee.db.m7i.metal-48xl.hourly_price` | 12.816 |
| `oracle-ee.db.m7i.xlarge.hourly_price` | 0.356 |
| `oracle-ee.db.m8i.12xlarge.hourly_price` | 4.49 |
| `oracle-ee.db.m8i.16xlarge.hourly_price` | 5.98 |
| `oracle-ee.db.m8i.24xlarge.hourly_price` | 8.97 |
| `oracle-ee.db.m8i.2xlarge.hourly_price` | 0.75 |
| `oracle-ee.db.m8i.32xlarge.hourly_price` | 11.96 |
| `oracle-ee.db.m8i.48xlarge.hourly_price` | 17.94 |
| `oracle-ee.db.m8i.4xlarge.hourly_price` | 1.5 |
| `oracle-ee.db.m8i.8xlarge.hourly_price` | 2.99 |
| `oracle-ee.db.m8i.large.hourly_price` | 0.19 |
| `oracle-ee.db.m8i.metal-48xl.hourly_price` | 13.46 |
| `oracle-ee.db.m8i.metal-96xl.hourly_price` | 26.9136 |
| `oracle-ee.db.m8i.xlarge.hourly_price` | 0.37 |
| `oracle-ee.db.r3.2xlarge.hourly_price` | 0.945 |
| `oracle-ee.db.r3.4xlarge.hourly_price` | 1.89 |
| `oracle-ee.db.r3.large.hourly_price` | 0.24 |
| `oracle-ee.db.r3.xlarge.hourly_price` | 0.475 |
| `oracle-ee.db.r4.16xlarge.hourly_price` | 7.68 |
| `oracle-ee.db.r4.2xlarge.hourly_price` | 0.96 |
| `oracle-ee.db.r4.4xlarge.hourly_price` | 1.92 |
| `oracle-ee.db.r4.8xlarge.hourly_price` | 3.84 |
| `oracle-ee.db.r4.large.hourly_price` | 0.24 |
| `oracle-ee.db.r4.xlarge.hourly_price` | 0.48 |
| `oracle-ee.db.r5.12xlarge.hourly_price` | 5.592 |
| `oracle-ee.db.r5.12xlarge.tpc2.mem2x.hourly_price` | 11.184 |
| `oracle-ee.db.r5.16xlarge.hourly_price` | 7.456 |
| `oracle-ee.db.r5.24xlarge.hourly_price` | 11.184 |
| `oracle-ee.db.r5.2xlarge.hourly_price` | 0.932 |
| `oracle-ee.db.r5.2xlarge.tpc1.mem2x.hourly_price` | 1.864 |
| `oracle-ee.db.r5.2xlarge.tpc2.mem4x.hourly_price` | 3.728 |
| `oracle-ee.db.r5.2xlarge.tpc2.mem8x.hourly_price` | 7.456 |
| `oracle-ee.db.r5.4xlarge.hourly_price` | 1.864 |
| `oracle-ee.db.r5.4xlarge.tpc2.mem2x.hourly_price` | 3.728 |
| `oracle-ee.db.r5.4xlarge.tpc2.mem3x.hourly_price` | 5.592 |
| `oracle-ee.db.r5.4xlarge.tpc2.mem4x.hourly_price` | 7.456 |
| `oracle-ee.db.r5.6xlarge.tpc2.mem4x.hourly_price` | 11.184 |
| `oracle-ee.db.r5.8xlarge.hourly_price` | 3.728 |
| `oracle-ee.db.r5.8xlarge.tpc2.mem3x.hourly_price` | 11.184 |
| `oracle-ee.db.r5.large.hourly_price` | 0.233 |
| `oracle-ee.db.r5.large.tpc1.mem2x.hourly_price` | 0.466 |
| `oracle-ee.db.r5.xlarge.hourly_price` | 0.466 |
| `oracle-ee.db.r5.xlarge.tpc2.mem2x.hourly_price` | 0.932 |
| `oracle-ee.db.r5.xlarge.tpc2.mem4x.hourly_price` | 1.864 |
| `oracle-ee.db.r5b.12xlarge.hourly_price` | 6.615 |
| `oracle-ee.db.r5b.16xlarge.hourly_price` | 8.821 |
| `oracle-ee.db.r5b.24xlarge.hourly_price` | 13.231 |
| `oracle-ee.db.r5b.2xlarge.hourly_price` | 1.103 |
| `oracle-ee.db.r5b.2xlarge.tpc1.mem2x.hourly_price` | 2.205 |
| `oracle-ee.db.r5b.2xlarge.tpc2.mem4x.hourly_price` | 4.41 |
| `oracle-ee.db.r5b.2xlarge.tpc2.mem8x.hourly_price` | 8.821 |
| `oracle-ee.db.r5b.4xlarge.hourly_price` | 2.205 |
| `oracle-ee.db.r5b.4xlarge.tpc2.mem2x.hourly_price` | 4.41 |
| `oracle-ee.db.r5b.4xlarge.tpc2.mem3x.hourly_price` | 6.615 |
| `oracle-ee.db.r5b.4xlarge.tpc2.mem4x.hourly_price` | 8.821 |
| `oracle-ee.db.r5b.6xlarge.tpc2.mem4x.hourly_price` | 13.231 |
| `oracle-ee.db.r5b.8xlarge.hourly_price` | 4.41 |
| `oracle-ee.db.r5b.8xlarge.tpc2.mem3x.hourly_price` | 13.231 |
| `oracle-ee.db.r5b.large.hourly_price` | 0.276 |
| `oracle-ee.db.r5b.large.tpc1.mem2x.hourly_price` | 0.551 |
| `oracle-ee.db.r5b.xlarge.hourly_price` | 0.551 |
| `oracle-ee.db.r5b.xlarge.tpc2.mem2x.hourly_price` | 1.103 |
| `oracle-ee.db.r5b.xlarge.tpc2.mem4x.hourly_price` | 2.205 |
| `oracle-ee.db.r5d.12xlarge.hourly_price` | 6.392 |
| `oracle-ee.db.r5d.16xlarge.hourly_price` | 8.522 |
| `oracle-ee.db.r5d.24xlarge.hourly_price` | 12.783 |
| `oracle-ee.db.r5d.2xlarge.hourly_price` | 1.065 |
| `oracle-ee.db.r5d.4xlarge.hourly_price` | 2.131 |
| `oracle-ee.db.r5d.8xlarge.hourly_price` | 4.261 |
| `oracle-ee.db.r5d.large.hourly_price` | 0.266 |
| `oracle-ee.db.r5d.xlarge.hourly_price` | 0.533 |
| `oracle-ee.db.r6i.12xlarge.hourly_price` | 5.592 |
| `oracle-ee.db.r6i.16xlarge.hourly_price` | 7.456 |
| `oracle-ee.db.r6i.24xlarge.hourly_price` | 11.184 |
| `oracle-ee.db.r6i.2xlarge.hourly_price` | 0.932 |
| `oracle-ee.db.r6i.2xlarge.tpc1.mem2x.hourly_price` | 1.864 |
| `oracle-ee.db.r6i.2xlarge.tpc2.mem4x.hourly_price` | 3.728 |
| `oracle-ee.db.r6i.2xlarge.tpc2.mem8x.hourly_price` | 7.456 |
| `oracle-ee.db.r6i.32xlarge.hourly_price` | 14.912 |
| `oracle-ee.db.r6i.4xlarge.hourly_price` | 1.864 |
| `oracle-ee.db.r6i.4xlarge.tpc2.mem2x.hourly_price` | 3.728 |
| `oracle-ee.db.r6i.4xlarge.tpc2.mem3x.hourly_price` | 5.592 |
| `oracle-ee.db.r6i.4xlarge.tpc2.mem4x.hourly_price` | 7.456 |
| `oracle-ee.db.r6i.6xlarge.tpc2.mem4x.hourly_price` | 11.184 |
| `oracle-ee.db.r6i.8xlarge.hourly_price` | 3.728 |
| `oracle-ee.db.r6i.8xlarge.tpc2.mem3x.hourly_price` | 11.184 |
| `oracle-ee.db.r6i.8xlarge.tpc2.mem4x.hourly_price` | 14.912 |
| `oracle-ee.db.r6i.large.hourly_price` | 0.233 |
| `oracle-ee.db.r6i.large.tpc1.mem2x.hourly_price` | 0.466 |
| `oracle-ee.db.r6i.metal.hourly_price` | 11.184 |
| `oracle-ee.db.r6i.xlarge.hourly_price` | 0.466 |
| `oracle-ee.db.r6i.xlarge.tpc2.mem2x.hourly_price` | 0.932 |
| `oracle-ee.db.r6i.xlarge.tpc2.mem4x.hourly_price` | 1.864 |
| `oracle-ee.db.r6id.12xlarge.hourly_price` | 7.152 |
| `oracle-ee.db.r6id.16xlarge.hourly_price` | 9.536 |
| `oracle-ee.db.r6id.24xlarge.hourly_price` | 14.304 |
| `oracle-ee.db.r6id.2xlarge.hourly_price` | 1.192 |
| `oracle-ee.db.r6id.32xlarge.hourly_price` | 19.072 |
| `oracle-ee.db.r6id.4xlarge.hourly_price` | 2.384 |
| `oracle-ee.db.r6id.8xlarge.hourly_price` | 4.768 |
| `oracle-ee.db.r6id.large.hourly_price` | 0.298 |
| `oracle-ee.db.r6id.metal.hourly_price` | 14.304 |
| `oracle-ee.db.r6id.xlarge.hourly_price` | 0.596 |
| `oracle-ee.db.r6in.12xlarge.hourly_price` | 8.304 |
| `oracle-ee.db.r6in.16xlarge.hourly_price` | 11.072 |
| `oracle-ee.db.r6in.24xlarge.hourly_price` | 16.608 |
| `oracle-ee.db.r6in.2xlarge.hourly_price` | 1.384 |
| `oracle-ee.db.r6in.32xlarge.hourly_price` | 22.144 |
| `oracle-ee.db.r6in.4xlarge.hourly_price` | 2.768 |
| `oracle-ee.db.r6in.8xlarge.hourly_price` | 5.536 |
| `oracle-ee.db.r6in.large.hourly_price` | 0.346 |
| `oracle-ee.db.r6in.metal.hourly_price` | 16.608 |
| `oracle-ee.db.r6in.xlarge.hourly_price` | 0.692 |
| `oracle-ee.db.r7i.12xlarge.hourly_price` | 6 |
| `oracle-ee.db.r7i.16xlarge.hourly_price` | 8 |
| `oracle-ee.db.r7i.24xlarge.hourly_price` | 12 |
| `oracle-ee.db.r7i.2xlarge.hourly_price` | 1 |
| `oracle-ee.db.r7i.2xlarge.tpc2.mem4x.hourly_price` | 4 |
| `oracle-ee.db.r7i.2xlarge.tpc2.mem8x.hourly_price` | 8 |
| `oracle-ee.db.r7i.3xlarge.tpc2.mem4x.hourly_price` | 6 |
| `oracle-ee.db.r7i.48xlarge.hourly_price` | 24 |
| `oracle-ee.db.r7i.4xlarge.hourly_price` | 2 |
| `oracle-ee.db.r7i.4xlarge.tpc2.mem2x.hourly_price` | 4 |
| `oracle-ee.db.r7i.4xlarge.tpc2.mem3x.hourly_price` | 6 |
| `oracle-ee.db.r7i.4xlarge.tpc2.mem4x.hourly_price` | 8 |
| `oracle-ee.db.r7i.6xlarge.tpc2.mem2x.hourly_price` | 6 |
| `oracle-ee.db.r7i.6xlarge.tpc2.mem4x.hourly_price` | 12 |
| `oracle-ee.db.r7i.8xlarge.hourly_price` | 4 |
| `oracle-ee.db.r7i.8xlarge.tpc2.mem2x.hourly_price` | 8 |
| `oracle-ee.db.r7i.8xlarge.tpc2.mem3x.hourly_price` | 12 |
| `oracle-ee.db.r7i.large.hourly_price` | 0.25 |
| `oracle-ee.db.r7i.metal-24xl.hourly_price` | 9 |
| `oracle-ee.db.r7i.metal-48xl.hourly_price` | 18 |
| `oracle-ee.db.r7i.xlarge.hourly_price` | 0.5 |
| `oracle-ee.db.r7i.xlarge.tpc2.mem2x.hourly_price` | 1 |
| `oracle-ee.db.r7i.xlarge.tpc2.mem4x.hourly_price` | 2 |
| `oracle-ee.db.r8i.12xlarge.hourly_price` | 6.3 |
| `oracle-ee.db.r8i.16xlarge.hourly_price` | 8.4 |
| `oracle-ee.db.r8i.24xlarge.hourly_price` | 12.6 |
| `oracle-ee.db.r8i.2xlarge.hourly_price` | 1.05 |
| `oracle-ee.db.r8i.32xlarge.hourly_price` | 16.8 |
| `oracle-ee.db.r8i.48xlarge.hourly_price` | 25.2 |
| `oracle-ee.db.r8i.4xlarge.hourly_price` | 2.1 |
| `oracle-ee.db.r8i.8xlarge.hourly_price` | 4.2 |
| `oracle-ee.db.r8i.large.hourly_price` | 0.26 |
| `oracle-ee.db.r8i.metal-48xl.hourly_price` | 18.9 |
| `oracle-ee.db.r8i.metal-96xl.hourly_price` | 37.8014 |
| `oracle-ee.db.r8i.xlarge.hourly_price` | 0.53 |
| `oracle-ee.db.t2.2xlarge.hourly_price` | 0.544 |
| `oracle-ee.db.t2.large.hourly_price` | 0.136 |
| `oracle-ee.db.t2.medium.hourly_price` | 0.068 |
| `oracle-ee.db.t2.micro.hourly_price` | 0.017 |
| `oracle-ee.db.t2.small.hourly_price` | 0.034 |
| `oracle-ee.db.t2.xlarge.hourly_price` | 0.272 |
| `oracle-ee.db.t3.2xlarge.hourly_price` | 0.544 |
| `oracle-ee.db.t3.large.hourly_price` | 0.136 |
| `oracle-ee.db.t3.medium.hourly_price` | 0.068 |
| `oracle-ee.db.t3.small.hourly_price` | 0.034 |
| `oracle-ee.db.t3.xlarge.hourly_price` | 0.272 |
| `oracle-ee.db.x1.16xlarge.hourly_price` | 11.2 |
| `oracle-ee.db.x1.32xlarge.hourly_price` | 22.4 |
| `oracle-ee.db.x1e.16xlarge.hourly_price` | 22.4179 |
| `oracle-ee.db.x1e.2xlarge.hourly_price` | 2.8022 |
| `oracle-ee.db.x1e.32xlarge.hourly_price` | 44.8358 |
| `oracle-ee.db.x1e.4xlarge.hourly_price` | 5.6045 |
| `oracle-ee.db.x1e.8xlarge.hourly_price` | 11.209 |
| `oracle-ee.db.x1e.xlarge.hourly_price` | 1.4011 |
| `oracle-ee.db.x2idn.16xlarge.hourly_price` | 11.2 |
| `oracle-ee.db.x2idn.24xlarge.hourly_price` | 16.8 |
| `oracle-ee.db.x2idn.32xlarge.hourly_price` | 22.4 |
| `oracle-ee.db.x2idn.metal.hourly_price` | 16.8 |
| `oracle-ee.db.x2iedn.16xlarge.hourly_price` | 30.432 |
| `oracle-ee.db.x2iedn.24xlarge.hourly_price` | 45.648 |
| `oracle-ee.db.x2iedn.2xlarge.hourly_price` | 3.804 |
| `oracle-ee.db.x2iedn.32xlarge.hourly_price` | 60.864 |
| `oracle-ee.db.x2iedn.4xlarge.hourly_price` | 7.608 |
| `oracle-ee.db.x2iedn.8xlarge.hourly_price` | 15.216 |
| `oracle-ee.db.x2iedn.metal.hourly_price` | 45.648 |
| `oracle-ee.db.x2iedn.xlarge.hourly_price` | 1.902 |
| `oracle-ee.db.x2iezn.12xlarge.hourly_price` | 18.215 |
| `oracle-ee.db.x2iezn.2xlarge.hourly_price` | 3.036 |
| `oracle-ee.db.x2iezn.4xlarge.hourly_price` | 6.072 |
| `oracle-ee.db.x2iezn.6xlarge.hourly_price` | 9.107 |
| `oracle-ee.db.x2iezn.8xlarge.hourly_price` | 12.143 |
| `oracle-ee.db.x2iezn.metal.hourly_price` | 13.661 |
| `oracle-ee.db.z1d.12xlarge.hourly_price` | 8.208 |
| `oracle-ee.db.z1d.2xlarge.hourly_price` | 1.368 |
| `oracle-ee.db.z1d.3xlarge.hourly_price` | 2.052 |
| `oracle-ee.db.z1d.6xlarge.hourly_price` | 4.104 |
| `oracle-ee.db.z1d.large.hourly_price` | 0.342 |
| `oracle-ee.db.z1d.xlarge.hourly_price` | 0.683 |
| `postgres.db.m1.large.hourly_price` | 0.245 |
| `postgres.db.m1.medium.hourly_price` | 0.12 |
| `postgres.db.m1.small.hourly_price` | 0.06 |
| `postgres.db.m1.xlarge.hourly_price` | 0.49 |
| `postgres.db.m2.2xlarge.hourly_price` | 0.69 |
| `postgres.db.m2.4xlarge.hourly_price` | 1.39 |
| `postgres.db.m2.xlarge.hourly_price` | 0.345 |
| `postgres.db.m3.2xlarge.hourly_price` | 0.775 |
| `postgres.db.m3.large.hourly_price` | 0.195 |
| `postgres.db.m3.medium.hourly_price` | 0.095 |
| `postgres.db.m3.xlarge.hourly_price` | 0.39 |
| `postgres.db.m4.10xlarge.hourly_price` | 3.654 |
| `postgres.db.m4.16xlarge.hourly_price` | 5.844 |
| `postgres.db.m4.2xlarge.hourly_price` | 0.73 |
| `postgres.db.m4.4xlarge.hourly_price` | 1.461 |
| `postgres.db.m4.large.hourly_price` | 0.182 |
| `postgres.db.m4.xlarge.hourly_price` | 0.365 |
| `postgres.db.m5.12xlarge.hourly_price` | 4.272 |
| `postgres.db.m5.16xlarge.hourly_price` | 5.696 |
| `postgres.db.m5.24xlarge.hourly_price` | 8.544 |
| `postgres.db.m5.2xlarge.hourly_price` | 0.712 |
| `postgres.db.m5.4xlarge.hourly_price` | 1.424 |
| `postgres.db.m5.8xlarge.hourly_price` | 2.848 |
| `postgres.db.m5.large.hourly_price` | 0.178 |
| `postgres.db.m5.xlarge.hourly_price` | 0.356 |
| `postgres.db.m5d.12xlarge.hourly_price` | 5.028 |
| `postgres.db.m5d.16xlarge.hourly_price` | 6.705 |
| `postgres.db.m5d.24xlarge.hourly_price` | 10.057 |
| `postgres.db.m5d.2xlarge.hourly_price` | 0.838 |
| `postgres.db.m5d.4xlarge.hourly_price` | 1.676 |
| `postgres.db.m5d.8xlarge.hourly_price` | 3.352 |
| `postgres.db.m5d.large.hourly_price` | 0.21 |
| `postgres.db.m5d.xlarge.hourly_price` | 0.419 |
| `postgres.db.m6g.12xlarge.hourly_price` | 3.816 |
| `postgres.db.m6g.16xlarge.hourly_price` | 5.088 |
| `postgres.db.m6g.2xlarge.hourly_price` | 0.636 |
| `postgres.db.m6g.4xlarge.hourly_price` | 1.272 |
| `postgres.db.m6g.8xlarge.hourly_price` | 2.544 |
| `postgres.db.m6g.large.hourly_price` | 0.159 |
| `postgres.db.m6g.xlarge.hourly_price` | 0.318 |
| `postgres.db.m6gd.12xlarge.hourly_price` | 4.48 |
| `postgres.db.m6gd.16xlarge.hourly_price` | 5.973 |
| `postgres.db.m6gd.2xlarge.hourly_price` | 0.747 |
| `postgres.db.m6gd.4xlarge.hourly_price` | 1.493 |
| `postgres.db.m6gd.8xlarge.hourly_price` | 2.987 |
| `postgres.db.m6gd.large.hourly_price` | 0.187 |
| `postgres.db.m6gd.xlarge.hourly_price` | 0.373 |
| `postgres.db.m6i.12xlarge.hourly_price` | 4.272 |
| `postgres.db.m6i.16xlarge.hourly_price` | 5.696 |
| `postgres.db.m6i.24xlarge.hourly_price` | 8.544 |
| `postgres.db.m6i.2xlarge.hourly_price` | 0.712 |
| `postgres.db.m6i.32xlarge.hourly_price` | 11.392 |
| `postgres.db.m6i.4xlarge.hourly_price` | 1.424 |
| `postgres.db.m6i.8xlarge.hourly_price` | 2.848 |
| `postgres.db.m6i.large.hourly_price` | 0.178 |
| `postgres.db.m6i.xlarge.hourly_price` | 0.356 |
| `postgres.db.m6id.12xlarge.hourly_price` | 5.381 |
| `postgres.db.m6id.16xlarge.hourly_price` | 7.174 |
| `postgres.db.m6id.24xlarge.hourly_price` | 10.761 |
| `postgres.db.m6id.2xlarge.hourly_price` | 0.897 |
| `postgres.db.m6id.32xlarge.hourly_price` | 14.349 |
| `postgres.db.m6id.4xlarge.hourly_price` | 1.794 |
| `postgres.db.m6id.8xlarge.hourly_price` | 3.587 |
| `postgres.db.m6id.large.hourly_price` | 0.224 |
| `postgres.db.m6id.xlarge.hourly_price` | 0.448 |
| `postgres.db.m6idn.12xlarge.hourly_price` | 7.08 |
| `postgres.db.m6idn.16xlarge.hourly_price` | 9.44 |
| `postgres.db.m6idn.24xlarge.hourly_price` | 14.16 |
| `postgres.db.m6idn.2xlarge.hourly_price` | 1.18 |
| `postgres.db.m6idn.32xlarge.hourly_price` | 18.88 |
| `postgres.db.m6idn.4xlarge.hourly_price` | 2.36 |
| `postgres.db.m6idn.8xlarge.hourly_price` | 4.72 |
| `postgres.db.m6idn.large.hourly_price` | 0.295 |
| `postgres.db.m6idn.xlarge.hourly_price` | 0.59 |
| `postgres.db.m6in.12xlarge.hourly_price` | 6.197 |
| `postgres.db.m6in.16xlarge.hourly_price` | 8.262 |
| `postgres.db.m6in.24xlarge.hourly_price` | 12.394 |
| `postgres.db.m6in.2xlarge.hourly_price` | 1.033 |
| `postgres.db.m6in.32xlarge.hourly_price` | 16.525 |
| `postgres.db.m6in.4xlarge.hourly_price` | 2.066 |
| `postgres.db.m6in.8xlarge.hourly_price` | 4.131 |
| `postgres.db.m6in.large.hourly_price` | 0.258 |
| `postgres.db.m6in.xlarge.hourly_price` | 0.516 |
| `postgres.db.m7g.12xlarge.hourly_price` | 4.044 |
| `postgres.db.m7g.16xlarge.hourly_price` | 5.392 |
| `postgres.db.m7g.2xlarge.hourly_price` | 0.674 |
| `postgres.db.m7g.4xlarge.hourly_price` | 1.348 |
| `postgres.db.m7g.8xlarge.hourly_price` | 2.696 |
| `postgres.db.m7g.large.hourly_price` | 0.168 |
| `postgres.db.m7g.xlarge.hourly_price` | 0.337 |
| `postgres.db.m7i.12xlarge.hourly_price` | 4.272 |
| `postgres.db.m7i.16xlarge.hourly_price` | 5.696 |
| `postgres.db.m7i.24xlarge.hourly_price` | 8.544 |
| `postgres.db.m7i.2xlarge.hourly_price` | 0.712 |
| `postgres.db.m7i.48xlarge.hourly_price` | 17.088 |
| `postgres.db.m7i.4xlarge.hourly_price` | 1.424 |
| `postgres.db.m7i.8xlarge.hourly_price` | 2.848 |
| `postgres.db.m7i.large.hourly_price` | 0.178 |
| `postgres.db.m7i.xlarge.hourly_price` | 0.356 |
| `postgres.db.m8a.12xlarge.hourly_price` | 5.1576 |
| `postgres.db.m8a.16xlarge.hourly_price` | 6.8768 |
| `postgres.db.m8a.24xlarge.hourly_price` | 10.3152 |
| `postgres.db.m8a.2xlarge.hourly_price` | 0.8596 |
| `postgres.db.m8a.48xlarge.hourly_price` | 20.6304 |
| `postgres.db.m8a.4xlarge.hourly_price` | 1.7192 |
| `postgres.db.m8a.8xlarge.hourly_price` | 3.4384 |
| `postgres.db.m8a.large.hourly_price` | 0.2149 |
| `postgres.db.m8a.xlarge.hourly_price` | 0.4298 |
| `postgres.db.m8g.12xlarge.hourly_price` | 4.032 |
| `postgres.db.m8g.16xlarge.hourly_price` | 5.376 |
| `postgres.db.m8g.24xlarge.hourly_price` | 8.064 |
| `postgres.db.m8g.2xlarge.hourly_price` | 0.672 |
| `postgres.db.m8g.48xlarge.hourly_price` | 16.128 |
| `postgres.db.m8g.4xlarge.hourly_price` | 1.344 |
| `postgres.db.m8g.8xlarge.hourly_price` | 2.688 |
| `postgres.db.m8g.large.hourly_price` | 0.168 |
| `postgres.db.m8g.xlarge.hourly_price` | 0.336 |
| `postgres.db.m8gd.12xlarge.hourly_price` | 4.7424 |
| `postgres.db.m8gd.16xlarge.hourly_price` | 6.3232 |
| `postgres.db.m8gd.24xlarge.hourly_price` | 9.4848 |
| `postgres.db.m8gd.2xlarge.hourly_price` | 0.7904 |
| `postgres.db.m8gd.48xlarge.hourly_price` | 18.9696 |
| `postgres.db.m8gd.4xlarge.hourly_price` | 1.5808 |
| `postgres.db.m8gd.8xlarge.hourly_price` | 3.1616 |
| `postgres.db.m8gd.large.hourly_price` | 0.1976 |
| `postgres.db.m8gd.xlarge.hourly_price` | 0.3952 |
| `postgres.db.m9g.12xlarge.hourly_price` | 4.395 |
| `postgres.db.m9g.16xlarge.hourly_price` | 5.86 |
| `postgres.db.m9g.24xlarge.hourly_price` | 8.79 |
| `postgres.db.m9g.2xlarge.hourly_price` | 0.732 |
| `postgres.db.m9g.48xlarge.hourly_price` | 17.58 |
| `postgres.db.m9g.4xlarge.hourly_price` | 1.465 |
| `postgres.db.m9g.8xlarge.hourly_price` | 2.93 |
| `postgres.db.m9g.large.hourly_price` | 0.183 |
| `postgres.db.m9g.xlarge.hourly_price` | 0.366 |
| `postgres.db.r3.2xlarge.hourly_price` | 0.995 |
| `postgres.db.r3.4xlarge.hourly_price` | 1.99 |
| `postgres.db.r3.8xlarge.hourly_price` | 3.98 |
| `postgres.db.r3.large.hourly_price` | 0.25 |
| `postgres.db.r3.xlarge.hourly_price` | 0.5 |
| `postgres.db.r4.16xlarge.hourly_price` | 8 |
| `postgres.db.r4.2xlarge.hourly_price` | 1 |
| `postgres.db.r4.4xlarge.hourly_price` | 2 |
| `postgres.db.r4.8xlarge.hourly_price` | 4 |
| `postgres.db.r4.large.hourly_price` | 0.25 |
| `postgres.db.r4.xlarge.hourly_price` | 0.5 |
| `postgres.db.r5.12xlarge.hourly_price` | 6 |
| `postgres.db.r5.16xlarge.hourly_price` | 8 |
| `postgres.db.r5.24xlarge.hourly_price` | 12 |
| `postgres.db.r5.2xlarge.hourly_price` | 1 |
| `postgres.db.r5.4xlarge.hourly_price` | 2 |
| `postgres.db.r5.8xlarge.hourly_price` | 4 |
| `postgres.db.r5.large.hourly_price` | 0.25 |
| `postgres.db.r5.xlarge.hourly_price` | 0.5 |
| `postgres.db.r5b.12xlarge.hourly_price` | 7.104 |
| `postgres.db.r5b.16xlarge.hourly_price` | 9.472 |
| `postgres.db.r5b.24xlarge.hourly_price` | 14.208 |
| `postgres.db.r5b.2xlarge.hourly_price` | 1.184 |
| `postgres.db.r5b.4xlarge.hourly_price` | 2.368 |
| `postgres.db.r5b.8xlarge.hourly_price` | 4.736 |
| `postgres.db.r5b.large.hourly_price` | 0.296 |
| `postgres.db.r5b.xlarge.hourly_price` | 0.592 |
| `postgres.db.r5d.12xlarge.hourly_price` | 6.857 |
| `postgres.db.r5d.16xlarge.hourly_price` | 9.143 |
| `postgres.db.r5d.24xlarge.hourly_price` | 13.714 |
| `postgres.db.r5d.2xlarge.hourly_price` | 1.143 |
| `postgres.db.r5d.4xlarge.hourly_price` | 2.286 |
| `postgres.db.r5d.8xlarge.hourly_price` | 4.571 |
| `postgres.db.r5d.large.hourly_price` | 0.286 |
| `postgres.db.r5d.xlarge.hourly_price` | 0.571 |
| `postgres.db.r6g.12xlarge.hourly_price` | 5.395 |
| `postgres.db.r6g.16xlarge.hourly_price` | 7.194 |
| `postgres.db.r6g.2xlarge.hourly_price` | 0.899 |
| `postgres.db.r6g.4xlarge.hourly_price` | 1.798 |
| `postgres.db.r6g.8xlarge.hourly_price` | 3.597 |
| `postgres.db.r6g.large.hourly_price` | 0.225 |
| `postgres.db.r6g.xlarge.hourly_price` | 0.45 |
| `postgres.db.r6gd.12xlarge.hourly_price` | 6.171 |
| `postgres.db.r6gd.16xlarge.hourly_price` | 8.229 |
| `postgres.db.r6gd.2xlarge.hourly_price` | 1.029 |
| `postgres.db.r6gd.4xlarge.hourly_price` | 2.057 |
| `postgres.db.r6gd.8xlarge.hourly_price` | 4.114 |
| `postgres.db.r6gd.large.hourly_price` | 0.257 |
| `postgres.db.r6gd.xlarge.hourly_price` | 0.514 |
| `postgres.db.r6i.12xlarge.hourly_price` | 6 |
| `postgres.db.r6i.16xlarge.hourly_price` | 8 |
| `postgres.db.r6i.24xlarge.hourly_price` | 12 |
| `postgres.db.r6i.2xlarge.hourly_price` | 1 |
| `postgres.db.r6i.32xlarge.hourly_price` | 16 |
| `postgres.db.r6i.4xlarge.hourly_price` | 2 |
| `postgres.db.r6i.8xlarge.hourly_price` | 4 |
| `postgres.db.r6i.large.hourly_price` | 0.25 |
| `postgres.db.r6i.xlarge.hourly_price` | 0.5 |
| `postgres.db.r6id.12xlarge.hourly_price` | 7.157 |
| `postgres.db.r6id.16xlarge.hourly_price` | 9.543 |
| `postgres.db.r6id.24xlarge.hourly_price` | 14.314 |
| `postgres.db.r6id.2xlarge.hourly_price` | 1.193 |
| `postgres.db.r6id.32xlarge.hourly_price` | 19.086 |
| `postgres.db.r6id.4xlarge.hourly_price` | 2.386 |
| `postgres.db.r6id.8xlarge.hourly_price` | 4.771 |
| `postgres.db.r6id.large.hourly_price` | 0.298 |
| `postgres.db.r6id.xlarge.hourly_price` | 0.596 |
| `postgres.db.r6idn.12xlarge.hourly_price` | 9.304 |
| `postgres.db.r6idn.16xlarge.hourly_price` | 12.405 |
| `postgres.db.r6idn.24xlarge.hourly_price` | 18.608 |
| `postgres.db.r6idn.2xlarge.hourly_price` | 1.551 |
| `postgres.db.r6idn.32xlarge.hourly_price` | 24.81 |
| `postgres.db.r6idn.4xlarge.hourly_price` | 3.101 |
| `postgres.db.r6idn.8xlarge.hourly_price` | 6.203 |
| `postgres.db.r6idn.large.hourly_price` | 0.388 |
| `postgres.db.r6idn.xlarge.hourly_price` | 0.775 |
| `postgres.db.r6in.12xlarge.hourly_price` | 8.302 |
| `postgres.db.r6in.16xlarge.hourly_price` | 11.069 |
| `postgres.db.r6in.24xlarge.hourly_price` | 16.603 |
| `postgres.db.r6in.2xlarge.hourly_price` | 1.384 |
| `postgres.db.r6in.32xlarge.hourly_price` | 22.138 |
| `postgres.db.r6in.4xlarge.hourly_price` | 2.767 |
| `postgres.db.r6in.8xlarge.hourly_price` | 5.534 |
| `postgres.db.r6in.large.hourly_price` | 0.346 |
| `postgres.db.r6in.xlarge.hourly_price` | 0.692 |
| `postgres.db.r7g.12xlarge.hourly_price` | 5.738 |
| `postgres.db.r7g.16xlarge.hourly_price` | 7.65 |
| `postgres.db.r7g.2xlarge.hourly_price` | 0.956 |
| `postgres.db.r7g.4xlarge.hourly_price` | 1.913 |
| `postgres.db.r7g.8xlarge.hourly_price` | 3.825 |
| `postgres.db.r7g.large.hourly_price` | 0.239 |
| `postgres.db.r7g.xlarge.hourly_price` | 0.478 |
| `postgres.db.r7i.12xlarge.hourly_price` | 6 |
| `postgres.db.r7i.16xlarge.hourly_price` | 8 |
| `postgres.db.r7i.24xlarge.hourly_price` | 12 |
| `postgres.db.r7i.2xlarge.hourly_price` | 1 |
| `postgres.db.r7i.48xlarge.hourly_price` | 24 |
| `postgres.db.r7i.4xlarge.hourly_price` | 2 |
| `postgres.db.r7i.8xlarge.hourly_price` | 4 |
| `postgres.db.r7i.large.hourly_price` | 0.25 |
| `postgres.db.r7i.xlarge.hourly_price` | 0.5 |
| `postgres.db.r8a.12xlarge.hourly_price` | 7.2456 |
| `postgres.db.r8a.16xlarge.hourly_price` | 9.6608 |
| `postgres.db.r8a.24xlarge.hourly_price` | 14.4912 |
| `postgres.db.r8a.2xlarge.hourly_price` | 1.2076 |
| `postgres.db.r8a.48xlarge.hourly_price` | 28.9824 |
| `postgres.db.r8a.4xlarge.hourly_price` | 2.4152 |
| `postgres.db.r8a.8xlarge.hourly_price` | 4.8304 |
| `postgres.db.r8a.large.hourly_price` | 0.3019 |
| `postgres.db.r8a.xlarge.hourly_price` | 0.6038 |
| `postgres.db.r8g.12xlarge.hourly_price` | 5.736 |
| `postgres.db.r8g.16xlarge.hourly_price` | 7.648 |
| `postgres.db.r8g.24xlarge.hourly_price` | 11.472 |
| `postgres.db.r8g.2xlarge.hourly_price` | 0.956 |
| `postgres.db.r8g.48xlarge.hourly_price` | 22.944 |
| `postgres.db.r8g.4xlarge.hourly_price` | 1.912 |
| `postgres.db.r8g.8xlarge.hourly_price` | 3.824 |
| `postgres.db.r8g.large.hourly_price` | 0.239 |
| `postgres.db.r8g.xlarge.hourly_price` | 0.478 |
| `postgres.db.r8gd.12xlarge.hourly_price` | 6.552 |
| `postgres.db.r8gd.16xlarge.hourly_price` | 8.736 |
| `postgres.db.r8gd.24xlarge.hourly_price` | 13.104 |
| `postgres.db.r8gd.2xlarge.hourly_price` | 1.092 |
| `postgres.db.r8gd.48xlarge.hourly_price` | 26.208 |
| `postgres.db.r8gd.4xlarge.hourly_price` | 2.184 |
| `postgres.db.r8gd.8xlarge.hourly_price` | 4.368 |
| `postgres.db.r8gd.large.hourly_price` | 0.273 |
| `postgres.db.r8gd.xlarge.hourly_price` | 0.546 |
| `postgres.db.r9g.12xlarge.hourly_price` | 5.7648 |
| `postgres.db.r9g.16xlarge.hourly_price` | 7.6864 |
| `postgres.db.r9g.24xlarge.hourly_price` | 11.5296 |
| `postgres.db.r9g.2xlarge.hourly_price` | 0.9608 |
| `postgres.db.r9g.48xlarge.hourly_price` | 23.0592 |
| `postgres.db.r9g.4xlarge.hourly_price` | 1.9216 |
| `postgres.db.r9g.8xlarge.hourly_price` | 3.8432 |
| `postgres.db.r9g.large.hourly_price` | 0.2402 |
| `postgres.db.r9g.xlarge.hourly_price` | 0.4804 |
| `postgres.db.t1.micro.hourly_price` | 0.026 |
| `postgres.db.t2.2xlarge.hourly_price` | 0.58 |
| `postgres.db.t2.large.hourly_price` | 0.145 |
| `postgres.db.t2.medium.hourly_price` | 0.073 |
| `postgres.db.t2.micro.hourly_price` | 0.018 |
| `postgres.db.t2.small.hourly_price` | 0.036 |
| `postgres.db.t2.xlarge.hourly_price` | 0.29 |
| `postgres.db.t3.2xlarge.hourly_price` | 0.579 |
| `postgres.db.t3.large.hourly_price` | 0.145 |
| `postgres.db.t3.medium.hourly_price` | 0.072 |
| `postgres.db.t3.micro.hourly_price` | 0.018 |
| `postgres.db.t3.small.hourly_price` | 0.036 |
| `postgres.db.t3.xlarge.hourly_price` | 0.29 |
| `postgres.db.t4g.2xlarge.hourly_price` | 0.517 |
| `postgres.db.t4g.large.hourly_price` | 0.129 |
| `postgres.db.t4g.medium.hourly_price` | 0.065 |
| `postgres.db.t4g.micro.hourly_price` | 0.016 |
| `postgres.db.t4g.small.hourly_price` | 0.032 |
| `postgres.db.t4g.xlarge.hourly_price` | 0.258 |
| `postgres.db.x2g.12xlarge.hourly_price` | 7.824 |
| `postgres.db.x2g.16xlarge.hourly_price` | 10.432 |
| `postgres.db.x2g.2xlarge.hourly_price` | 1.304 |
| `postgres.db.x2g.4xlarge.hourly_price` | 2.608 |
| `postgres.db.x2g.8xlarge.hourly_price` | 5.216 |
| `postgres.db.x2g.large.hourly_price` | 0.326 |
| `postgres.db.x2g.xlarge.hourly_price` | 0.652 |
| `postgres.db.x2iedn.16xlarge.hourly_price` | 30.432 |
| `postgres.db.x2iedn.24xlarge.hourly_price` | 45.648 |
| `postgres.db.x2iedn.2xlarge.hourly_price` | 3.804 |
| `postgres.db.x2iedn.32xlarge.hourly_price` | 60.864 |
| `postgres.db.x2iedn.4xlarge.hourly_price` | 7.608 |
| `postgres.db.x2iedn.8xlarge.hourly_price` | 15.216 |
| `postgres.db.x2iedn.xlarge.hourly_price` | 1.902 |
| `sqlserver-ee.db.m4.10xlarge.hourly_price` | 23.362 |
| `sqlserver-ee.db.m4.16xlarge.hourly_price` | 37.376 |
| `sqlserver-ee.db.m4.2xlarge.hourly_price` | 4.672 |
| `sqlserver-ee.db.m4.4xlarge.hourly_price` | 9.345 |
| `sqlserver-ee.db.m4.xlarge.hourly_price` | 2.336 |
| `sqlserver-ee.db.m5.12xlarge.hourly_price` | 28.032 |
| `sqlserver-ee.db.m5.16xlarge.hourly_price` | 37.376 |
| `sqlserver-ee.db.m5.24xlarge.hourly_price` | 56.064 |
| `sqlserver-ee.db.m5.2xlarge.hourly_price` | 4.672 |
| `sqlserver-ee.db.m5.4xlarge.hourly_price` | 9.345 |
| `sqlserver-ee.db.m5.8xlarge.hourly_price` | 18.688 |
| `sqlserver-ee.db.m5.xlarge.hourly_price` | 2.336 |
| `sqlserver-ee.db.m5d.12xlarge.hourly_price` | 28.65 |
| `sqlserver-ee.db.m5d.16xlarge.hourly_price` | 38.2 |
| `sqlserver-ee.db.m5d.24xlarge.hourly_price` | 57.3 |
| `sqlserver-ee.db.m5d.2xlarge.hourly_price` | 4.775 |
| `sqlserver-ee.db.m5d.4xlarge.hourly_price` | 9.55 |
| `sqlserver-ee.db.m5d.8xlarge.hourly_price` | 19.1 |
| `sqlserver-ee.db.m5d.xlarge.hourly_price` | 2.388 |
| `sqlserver-ee.db.m6i.12xlarge.hourly_price` | 28.032 |
| `sqlserver-ee.db.m6i.16xlarge.hourly_price` | 37.376 |
| `sqlserver-ee.db.m6i.24xlarge.hourly_price` | 56.064 |
| `sqlserver-ee.db.m6i.2xlarge.hourly_price` | 4.672 |
| `sqlserver-ee.db.m6i.32xlarge.hourly_price` | 74.752 |
| `sqlserver-ee.db.m6i.4xlarge.hourly_price` | 9.345 |
| `sqlserver-ee.db.m6i.8xlarge.hourly_price` | 18.688 |
| `sqlserver-ee.db.m6i.xlarge.hourly_price` | 2.336 |
| `sqlserver-ee.db.r4.16xlarge.hourly_price` | 40.016 |
| `sqlserver-ee.db.r4.2xlarge.hourly_price` | 5.002 |
| `sqlserver-ee.db.r4.4xlarge.hourly_price` | 10.004 |
| `sqlserver-ee.db.r4.8xlarge.hourly_price` | 20.008 |
| `sqlserver-ee.db.r4.xlarge.hourly_price` | 2.501 |
| `sqlserver-ee.db.r5.12xlarge.hourly_price` | 30.012 |
| `sqlserver-ee.db.r5.16xlarge.hourly_price` | 40.016 |
| `sqlserver-ee.db.r5.24xlarge.hourly_price` | 60.024 |
| `sqlserver-ee.db.r5.2xlarge.hourly_price` | 5.002 |
| `sqlserver-ee.db.r5.4xlarge.hourly_price` | 10.004 |
| `sqlserver-ee.db.r5.8xlarge.hourly_price` | 20.008 |
| `sqlserver-ee.db.r5.xlarge.hourly_price` | 2.501 |
| `sqlserver-ee.db.r5b.12xlarge.hourly_price` | 30.92 |
| `sqlserver-ee.db.r5b.16xlarge.hourly_price` | 41.226 |
| `sqlserver-ee.db.r5b.24xlarge.hourly_price` | 61.838 |
| `sqlserver-ee.db.r5b.2xlarge.hourly_price` | 5.153 |
| `sqlserver-ee.db.r5b.4xlarge.hourly_price` | 10.306 |
| `sqlserver-ee.db.r5b.8xlarge.hourly_price` | 20.613 |
| `sqlserver-ee.db.r5b.xlarge.hourly_price` | 2.577 |
| `sqlserver-ee.db.r5d.12xlarge.hourly_price` | 30.763 |
| `sqlserver-ee.db.r5d.16xlarge.hourly_price` | 41.018 |
| `sqlserver-ee.db.r5d.24xlarge.hourly_price` | 61.526 |
| `sqlserver-ee.db.r5d.2xlarge.hourly_price` | 5.127 |
| `sqlserver-ee.db.r5d.4xlarge.hourly_price` | 10.254 |
| `sqlserver-ee.db.r5d.8xlarge.hourly_price` | 20.509 |
| `sqlserver-ee.db.r5d.xlarge.hourly_price` | 2.564 |
| `sqlserver-ee.db.r6i.12xlarge.hourly_price` | 30.012 |
| `sqlserver-ee.db.r6i.16xlarge.hourly_price` | 40.016 |
| `sqlserver-ee.db.r6i.24xlarge.hourly_price` | 60.024 |
| `sqlserver-ee.db.r6i.2xlarge.hourly_price` | 5.002 |
| `sqlserver-ee.db.r6i.32xlarge.hourly_price` | 80.032 |
| `sqlserver-ee.db.r6i.4xlarge.hourly_price` | 10.004 |
| `sqlserver-ee.db.r6i.8xlarge.hourly_price` | 20.008 |
| `sqlserver-ee.db.r6i.xlarge.hourly_price` | 2.501 |
| `sqlserver-ee.db.t3.2xlarge.hourly_price` | 4.524 |
| `sqlserver-ee.db.t3.xlarge.hourly_price` | 2.262 |
| `sqlserver-ee.db.x1.16xlarge.hourly_price` | 48.739 |
| `sqlserver-ee.db.x1.32xlarge.hourly_price` | 97.478 |
| `sqlserver-ee.db.x1e.16xlarge.hourly_price` | 52.374 |
| `sqlserver-ee.db.x1e.2xlarge.hourly_price` | 6.547 |
| `sqlserver-ee.db.x1e.32xlarge.hourly_price` | 104.749 |
| `sqlserver-ee.db.x1e.4xlarge.hourly_price` | 13.094 |
| `sqlserver-ee.db.x1e.8xlarge.hourly_price` | 26.187 |
| `sqlserver-ee.db.x1e.xlarge.hourly_price` | 3.273 |
| `sqlserver-ee.db.x2iedn.16xlarge.hourly_price` | 54.2108 |
| `sqlserver-ee.db.x2iedn.24xlarge.hourly_price` | 81.3167 |
| `sqlserver-ee.db.x2iedn.2xlarge.hourly_price` | 6.7766 |
| `sqlserver-ee.db.x2iedn.32xlarge.hourly_price` | 108.423 |
| `sqlserver-ee.db.x2iedn.4xlarge.hourly_price` | 13.5532 |
| `sqlserver-ee.db.x2iedn.8xlarge.hourly_price` | 27.1054 |
| `sqlserver-ee.db.x2iedn.xlarge.hourly_price` | 3.3878 |
| `sqlserver-ee.db.z1d.12xlarge.hourly_price` | 32.074 |
| `sqlserver-ee.db.z1d.2xlarge.hourly_price` | 5.346 |
| `sqlserver-ee.db.z1d.3xlarge.hourly_price` | 8.018 |
| `sqlserver-ee.db.z1d.6xlarge.hourly_price` | 16.037 |
| `sqlserver-ee.db.z1d.xlarge.hourly_price` | 2.673 |
| `storage.backup_per_gb_month` | 0.095 |
| `storage.gp2_per_gb_month` | 0.115 |
| `storage.gp3_per_gb_month` | 0.115 |
| `storage.gp3_per_iops_month` | 0.02 |
| `storage.io1_per_gb_month` | 0.125 |
| `storage.io1_per_iops_month` | 0.1 |
| `storage.io2_per_gb_month` | 0.125 |
| `storage.io2_per_iops_month` | 0.1 |

### `redshift`

36 regions; 10 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `on_demand.dc2.8xlarge.hourly_price` | 4.8 |
| `on_demand.dc2.large.hourly_price` | 0.25 |
| `on_demand.ra3.16xlarge.hourly_price` | 13.04 |
| `on_demand.ra3.4xlarge.hourly_price` | 3.26 |
| `on_demand.ra3.large.hourly_price` | 0.543 |
| `on_demand.ra3.xlplus.hourly_price` | 1.086 |
| `on_demand.rg.12xlarge.hourly_price` | 9.128 |
| `on_demand.rg.4xlarge.hourly_price` | 3.04267 |
| `on_demand.rg.large.hourly_price` | 0.3801 |
| `on_demand.rg.xlarge.hourly_price` | 0.7602 |

### `s3`

36 regions; 35 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `data_transfer.out_per_gb` | 0.09 |
| `data_transfer.out_per_gb_above.10240` | 0.085 |
| `data_transfer.out_per_gb_above.153600` | 0.05 |
| `data_transfer.out_per_gb_above.51200` | 0.07 |
| `early_delete.GLACIER` | 0.0036 |
| `early_delete.GLACIER_IR` | 0.004 |
| `early_delete.ONEZONE_IA` | 0.01 |
| `early_delete.STANDARD_IA` | 0.0125 |
| `intelligent_tiering.archive_access_per_gb_month` | 0.0036 |
| `intelligent_tiering.archive_instant_access_per_gb_month` | 0.004 |
| `intelligent_tiering.deep_archive_access_per_gb_month` | 0.00099 |
| `intelligent_tiering.infrequent_access_per_gb_month` | 0.0125 |
| `intelligent_tiering.monitoring_per_1000_objects` | 0.0025 |
| `lifecycle_transition.DEEP_ARCHIVE` | 0.05 |
| `lifecycle_transition.GLACIER` | 0.03 |
| `lifecycle_transition.GLACIER_IR` | 0.02 |
| `lifecycle_transition.INTELLIGENT_TIERING` | 0.01 |
| `lifecycle_transition.ONEZONE_IA` | 0.01 |
| `lifecycle_transition.STANDARD_IA` | 0.01 |
| `requests.get_per_1000` | 0.0004 |
| `requests.put_per_1000` | 0.005 |
| `retrieval.GLACIER.standard_per_gb` | 0.01 |
| `retrieval.GLACIER_IR.per_gb` | 0.03 |
| `retrieval.ONEZONE_IA.per_gb` | 0.01 |
| `retrieval.STANDARD_IA.per_gb` | 0.01 |
| `storage.GLACIER.per_gb_month` | 0.0036 |
| `storage.GLACIER_IR.per_gb_month` | 0.004 |
| `storage.INTELLIGENT_TIERING.per_gb_month` | 0.023 |
| `storage.INTELLIGENT_TIERING.per_gb_month_above.51200` | 0.022 |
| `storage.INTELLIGENT_TIERING.per_gb_month_above.512000` | 0.021 |
| `storage.ONEZONE_IA.per_gb_month` | 0.01 |
| `storage.STANDARD.per_gb_month` | 0.023 |
| `storage.STANDARD.per_gb_month_above.51200` | 0.022 |
| `storage.STANDARD.per_gb_month_above.512000` | 0.021 |
| `storage.STANDARD_IA.per_gb_month` | 0.0125 |

### `sagemaker`

36 regions; 125 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `ml.c5.2xlarge.hourly_price` | 0.408 |
| `ml.c5.4xlarge.hourly_price` | 0.816 |
| `ml.c5.xlarge.hourly_price` | 0.204 |
| `ml.c6i.2xlarge.hourly_price` | 0.408 |
| `ml.c6i.xlarge.hourly_price` | 0.204 |
| `ml.c7i.2xlarge.inference_hourly_price` | 0.428 |
| `ml.c7i.2xlarge.notebook_hourly_price` | 0.428 |
| `ml.c7i.2xlarge.processing_hourly_price` | 0.4284 |
| `ml.c7i.2xlarge.training_hourly_price` | 0.4284 |
| `ml.c7i.2xlarge.transform_hourly_price` | 0.428 |
| `ml.c7i.4xlarge.inference_hourly_price` | 0.857 |
| `ml.c7i.4xlarge.notebook_hourly_price` | 0.857 |
| `ml.c7i.4xlarge.processing_hourly_price` | 0.8568 |
| `ml.c7i.4xlarge.training_hourly_price` | 0.8568 |
| `ml.c7i.4xlarge.transform_hourly_price` | 0.857 |
| `ml.c7i.xlarge.inference_hourly_price` | 0.214 |
| `ml.c7i.xlarge.notebook_hourly_price` | 0.214 |
| `ml.c7i.xlarge.processing_hourly_price` | 0.2142 |
| `ml.c7i.xlarge.training_hourly_price` | 0.2142 |
| `ml.c7i.xlarge.transform_hourly_price` | 0.214 |
| `ml.g4dn.12xlarge.hourly_price` | 4.89 |
| `ml.g4dn.2xlarge.hourly_price` | 0.94 |
| `ml.g4dn.xlarge.hourly_price` | 0.736 |
| `ml.g5.12xlarge.hourly_price` | 7.09 |
| `ml.g5.2xlarge.inference_hourly_price` | 1.515 |
| `ml.g5.2xlarge.notebook_hourly_price` | 1.52 |
| `ml.g5.2xlarge.processing_hourly_price` | 1.515 |
| `ml.g5.2xlarge.training_hourly_price` | 1.515 |
| `ml.g5.2xlarge.transform_hourly_price` | 1.515 |
| `ml.g5.48xlarge.hourly_price` | 20.36 |
| `ml.g5.xlarge.inference_hourly_price` | 1.408 |
| `ml.g5.xlarge.notebook_hourly_price` | 1.41 |
| `ml.g5.xlarge.processing_hourly_price` | 1.408 |
| `ml.g5.xlarge.training_hourly_price` | 1.408 |
| `ml.g5.xlarge.transform_hourly_price` | 1.408 |
| `ml.g6.12xlarge.hourly_price` | 5.752 |
| `ml.g6.2xlarge.hourly_price` | 1.222 |
| `ml.g6.xlarge.inference_hourly_price` | 1.1267 |
| `ml.g6.xlarge.notebook_hourly_price` | 1.127 |
| `ml.g6.xlarge.processing_hourly_price` | 1.12672 |
| `ml.g6.xlarge.training_hourly_price` | 1.127 |
| `ml.g6.xlarge.transform_hourly_price` | 1.1267 |
| `ml.inf2.xlarge.inference_hourly_price` | 0.99 |
| `ml.inf2.xlarge.notebook_hourly_price` | 0.99 |
| `ml.m5.12xlarge.hourly_price` | 2.765 |
| `ml.m5.2xlarge.hourly_price` | 0.461 |
| `ml.m5.4xlarge.hourly_price` | 0.922 |
| `ml.m5.large.inference_hourly_price` | 0.115 |
| `ml.m5.large.processing_hourly_price` | 0.115 |
| `ml.m5.large.training_hourly_price` | 0.115 |
| `ml.m5.large.transform_hourly_price` | 0.115 |
| `ml.m5.xlarge.hourly_price` | 0.23 |
| `ml.m6i.2xlarge.notebook_hourly_price` | 0.461 |
| `ml.m6i.2xlarge.processing_hourly_price` | 0.461 |
| `ml.m6i.2xlarge.training_hourly_price` | 0.461 |
| `ml.m6i.2xlarge.transform_hourly_price` | 0.461 |
| `ml.m6i.xlarge.notebook_hourly_price` | 0.23 |
| `ml.m6i.xlarge.training_hourly_price` | 0.23 |
| `ml.m6i.xlarge.transform_hourly_price` | 0.23 |
| `ml.m7i.2xlarge.inference_hourly_price` | 0.484 |
| `ml.m7i.2xlarge.notebook_hourly_price` | 0.484 |
| `ml.m7i.2xlarge.processing_hourly_price` | 0.48384 |
| `ml.m7i.2xlarge.training_hourly_price` | 0.48384 |
| `ml.m7i.2xlarge.transform_hourly_price` | 0.484 |
| `ml.m7i.4xlarge.inference_hourly_price` | 0.968 |
| `ml.m7i.4xlarge.notebook_hourly_price` | 0.968 |
| `ml.m7i.4xlarge.processing_hourly_price` | 0.96768 |
| `ml.m7i.4xlarge.training_hourly_price` | 0.96768 |
| `ml.m7i.4xlarge.transform_hourly_price` | 0.968 |
| `ml.m7i.large.inference_hourly_price` | 0.121 |
| `ml.m7i.large.notebook_hourly_price` | 0.121 |
| `ml.m7i.large.processing_hourly_price` | 0.12096 |
| `ml.m7i.large.training_hourly_price` | 0.12096 |
| `ml.m7i.large.transform_hourly_price` | 0.121 |
| `ml.m7i.xlarge.inference_hourly_price` | 0.242 |
| `ml.m7i.xlarge.notebook_hourly_price` | 0.242 |
| `ml.m7i.xlarge.processing_hourly_price` | 0.24192 |
| `ml.m7i.xlarge.training_hourly_price` | 0.24192 |
| `ml.m7i.xlarge.transform_hourly_price` | 0.242 |
| `ml.p4d.24xlarge.inference_hourly_price` | 25.2513 |
| `ml.p4d.24xlarge.notebook_hourly_price` | 25.2513 |
| `ml.p4d.24xlarge.training_hourly_price` | 25.2513 |
| `ml.p5.48xlarge.inference_hourly_price` | 63.296 |
| `ml.p5.48xlarge.notebook_hourly_price` | 63.296 |
| `ml.p5.48xlarge.training_hourly_price` | 63.296 |
| `ml.r5.2xlarge.inference_hourly_price` | 0.605 |
| `ml.r5.2xlarge.notebook_hourly_price` | 0.605 |
| `ml.r5.2xlarge.processing_hourly_price` | 0.605 |
| `ml.r5.2xlarge.training_hourly_price` | 0.605 |
| `ml.r5.4xlarge.inference_hourly_price` | 1.21 |
| `ml.r5.4xlarge.notebook_hourly_price` | 1.21 |
| `ml.r5.4xlarge.processing_hourly_price` | 1.21 |
| `ml.r5.4xlarge.training_hourly_price` | 1.21 |
| `ml.r5.xlarge.inference_hourly_price` | 0.302 |
| `ml.r5.xlarge.notebook_hourly_price` | 0.302 |
| `ml.r5.xlarge.processing_hourly_price` | 0.302 |
| `ml.r5.xlarge.training_hourly_price` | 0.302 |
| `ml.r7i.2xlarge.inference_hourly_price` | 0.635 |
| `ml.r7i.2xlarge.notebook_hourly_price` | 0.635 |
| `ml.r7i.2xlarge.processing_hourly_price` | 0.63504 |
| `ml.r7i.2xlarge.training_hourly_price` | 0.63504 |
| `ml.r7i.2xlarge.transform_hourly_price` | 0.635 |
| `ml.r7i.xlarge.inference_hourly_price` | 0.318 |
| `ml.r7i.xlarge.notebook_hourly_price` | 0.318 |
| `ml.r7i.xlarge.processing_hourly_price` | 0.31752 |
| `ml.r7i.xlarge.training_hourly_price` | 0.31752 |
| `ml.r7i.xlarge.transform_hourly_price` | 0.318 |
| `ml.t3.2xlarge.inference_hourly_price` | 0.39936 |
| `ml.t3.2xlarge.notebook_hourly_price` | 0.399 |
| `ml.t3.2xlarge.processing_hourly_price` | 0.399 |
| `ml.t3.2xlarge.training_hourly_price` | 0.399 |
| `ml.t3.large.inference_hourly_price` | 0.09984 |
| `ml.t3.large.notebook_hourly_price` | 0.1 |
| `ml.t3.large.processing_hourly_price` | 0.1 |
| `ml.t3.large.training_hourly_price` | 0.1 |
| `ml.t3.medium.inference_hourly_price` | 0.04992 |
| `ml.t3.medium.notebook_hourly_price` | 0.05 |
| `ml.t3.medium.processing_hourly_price` | 0.05 |
| `ml.t3.xlarge.inference_hourly_price` | 0.19968 |
| `ml.t3.xlarge.notebook_hourly_price` | 0.2 |
| `ml.t3.xlarge.processing_hourly_price` | 0.2 |
| `ml.t3.xlarge.training_hourly_price` | 0.2 |
| `ml.trn1.2xlarge.inference_hourly_price` | 1.55 |
| `ml.trn1.2xlarge.notebook_hourly_price` | 1.54 |
| `ml.trn1.2xlarge.training_hourly_price` | 1.54 |

### `secretsmanager`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `api_calls_per_10000` | 0.05 |
| `secret_per_month` | 0.4 |

### `sns`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `publish.fifo_per_million` | 0.3 |
| `publish.standard_per_million` | 0.5 |

### `sqs`

36 regions; 2 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `fifo.requests_per_million` | 0.5 |
| `standard.requests_per_million` | 0.4 |

### `vpc`

36 regions; 8 priced field(s) in `us-east-1`.

| Field | Value |
|---|---|
| `interface_endpoint.data_processing_per_gb` | 0.01 |
| `interface_endpoint.data_processing_per_gb_above.1048576` | 0.006 |
| `interface_endpoint.data_processing_per_gb_above.5242880` | 0.004 |
| `interface_endpoint.hourly_price` | 0.01 |
| `public_ipv4.idle_hourly_price` | 0.005 |
| `public_ipv4.in_use_hourly_price` | 0.005 |
| `transit_gateway.attachment_hourly_price` | 0.05 |
| `transit_gateway.data_processing_per_gb` | 0.02 |
