<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Pricing Schema Reference

Generated from `pricing/aws_pricing.schema.json`, the contract for the pricing data in `pricing/aws_pricing.json`. It lists every key `PricingLoader` reads; `tests/test_pricing_schema.py` fails if the loader and the schema disagree in either direction. `scripts/import_pricing.py` validates a new pricing artifact against it before the artifact replaces the bundled one.

Paths are relative to `services.<service>.<region>`, except the `platform_premiums`, `data_transfer` and `global` sections, which are top-level siblings of `services`. `<key>` is a map key: an instance type, engine, node type or memory size. **Required** means a complete region block must carry the key unless the artifact lists it in `provenance.omitted`; *planned* keys are requested but not read yet. Each exported service's AWS offer must be dated in `provenance.offers`.

## `platform_premiums`

Top-level and not per region: the delta that turns an EC2 instance type's Linux/Shared `hourly_price` into its rate on another operating system and tenancy. A type present has that platform; a type absent has no rate for it and CURGen falls back to the Linux/Shared rate with a diagnostic.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `platform_premiums.ec2.<key>.<key>.<key>` | no | USD per hour added to the Linux/Shared rate | 0 < x < 1000 |

## `data_transfer`

Top-level and not per service: what traffic between Availability Zones and between regions costs. The first `<key>` under `inter_region_per_gb` is the source region and the one under `exceptions` a destination. A source region can also list `unpriced` destinations, which AWS publishes no rate for; they bill `default` with a diagnostic.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `data_transfer.regional_per_gb` | no | USD per GB transferred between Availability Zones, each direction | 0 < x < 10 |
| `data_transfer.inter_region_per_gb.<key>.default` | yes | USD per GB sent from this region to another; the most common rate over all destinations | 0 < x < 10 |
| `data_transfer.inter_region_per_gb.<key>.exceptions.<key>` | no | USD per GB sent to this destination region, where it differs from default | 0 < x < 10 |

## `global`

Region-independent values, identical in every region: they are stored once at the top level instead of under each region block. `scripts/import_pricing.py` requires these keys too, and refuses an artifact that drops one.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `global.cloudwatch.dashboard_per_month` | yes (planned) | USD per dashboard-month, one global price: DashboardsUsageHour (over 50 metrics), which must equal DashboardsUsageHour-Basic (up to 50) | 0 < x < 100 |
| `global.eks.cluster.extended_support_hourly_price` | yes | USD per cluster-hour, extended-support surcharge; identical in every region | 0 < x < 10 |
| `global.rds.instance_vcpus.<key>` | no | vCPUs per DB instance class | None < x |

## `apigateway`

AWS offer: `AmazonApiGateway`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `REST.requests_per_million` | yes | USD per million requests, first paid tier | 0 < x < 10 |
| `REST.requests_per_million_above.<key>` | no |  | 0 < x |
| `HTTP.requests_per_million` | yes | USD per million requests, first paid tier | 0 < x < 10 |
| `HTTP.requests_per_million_above.<key>` | no |  | 0 < x |
| `WEBSOCKET.messages_per_million` | yes | USD per million messages, first paid tier | 0 < x < 10 |
| `WEBSOCKET.messages_per_million_above.<key>` | no |  | 0 < x |
| `WEBSOCKET.connection_minutes_per_million` | yes | USD per million connection-minutes | 0 < x < 10 |

## `athena`

AWS offer: `AmazonAthena`.

SQL queries and capacity reservations. Athena for Apache Spark and the DuckDB engine are not modelled.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `data_scanned_per_tb` | yes | USD per TB scanned, DataScannedInTB | 0 < x < 100 |
| `capacity_per_dpu_hour` | yes | USD per DPU-hour reserved, ReservedCapacityInDPUHours | 0 < x < 10 |

## `bedrock`

AWS offer: `AmazonBedrock`, `AmazonBedrockFoundationModels`, `AmazonBedrockService`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `models.<key>.<key>.<key>.input_per_million` | no | USD per million input tokens | 0 < x < 1000 |
| `models.<key>.<key>.<key>.output_per_million` | no | USD per million output tokens | 0 < x < 1000 |
| `models.<key>.<key>.<key>.cache_read_per_million` | no | USD per million cache read tokens | 0 < x < 1000 |
| `models.<key>.<key>.<key>.cache_write_per_million` | no | USD per million cache write tokens | 0 < x < 1000 |

## `cloudfront`

AWS offer: `AmazonCloudFront`.

CloudFront is priced by edge geography, not region. Each region block carries the rates of the geography the region belongs to.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `requests_per_10000` | yes | USD per 10,000 HTTPS requests | 0 < x < 10 |
| `data_transfer_first_10tb_per_gb` | yes | USD per GB, edge to internet, 0-10 TB/month | 0 < x < 10 |
| `data_transfer_next_40tb_per_gb` | yes | USD per GB, 10-50 TB/month | 0 < x < 10 |
| `data_transfer_next_100tb_per_gb` | yes | USD per GB, 50-150 TB/month | 0 < x < 10 |
| `data_transfer_next_350tb_per_gb` | yes | USD per GB, 150-500 TB/month | 0 < x < 10 |
| `data_transfer_next_524tb_per_gb` | yes | USD per GB, 500-1024 TB/month | 0 < x < 10 |
| `data_transfer_over_1024tb_per_gb` | yes | USD per GB, over 1024 TB/month | 0 < x < 10 |
| `data_transfer_over_5120tb_per_gb` | no | USD per GB, edge to internet, over 5 PB/month | 0 < x |

## `cloudwatch`

AWS offer: `AmazonCloudWatch`.

CloudWatch custom metrics, alarms and API requests, priced per region. Logs are in cloudwatchlogs and dashboards in global.cloudwatch. Prices are the published paid rates; the Global- free-tier rows are not exported.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `custom_metrics.per_metric_month` | yes (planned) | USD per metric-month, CW:MetricMonitorUsage, first tier | 0 < x < 10 |
| `custom_metrics.per_metric_month_above.<key>` | no (planned) |  | 0 < x |
| `alarms.standard_per_month` | yes (planned) | USD per alarm metric-month, CW:AlarmMonitorUsage | 0 < x < 10 |
| `alarms.high_resolution_per_month` | yes (planned) | USD per alarm metric-month, CW:HighResAlarmMonitorUsage | 0 < x < 10 |
| `alarms.composite_per_month` | yes (planned) | USD per composite alarm-month, CW:CompositeAlarmMonitorUsage | 0 < x < 10 |
| `api_requests.requests_per_thousand` | yes (planned) | USD per 1,000 API requests, CW:Requests | 0 < x < 10 |
| `api_requests.get_metric_data_per_thousand_metrics` | yes (planned) | USD per 1,000 metrics requested with GetMetricData, CW:GMD-Metrics | 0 < x < 10 |

## `cloudwatchlogs`

AWS offer: `AmazonCloudWatch`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `ingestion_per_gb` | yes | USD per GB ingested, Standard log class, first tier | 0 < x < 10 |
| `storage_per_gb_month` | yes | USD per GB-month archived | 0 < x < 10 |

## `dynamodb`

AWS offer: `AmazonDynamoDB`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `provisioned.write_capacity_unit_per_hour` | yes | USD per WCU-hour | 0 < x < 100 |
| `provisioned.read_capacity_unit_per_hour` | yes | USD per RCU-hour | 0 < x < 100 |
| `on_demand.write_request_per_million` | yes | USD per million write request units | 0 < x < 100 |
| `on_demand.read_request_per_million` | yes | USD per million read request units | 0 < x < 100 |
| `storage.gb_per_hour` | yes | USD per GB-hour (GB-month price / 730, 6 dp) | 0 < x < 100 |
| `standard_ia.provisioned.write_capacity_unit_per_hour` | yes | USD per WCU-hour | 0 < x < 100 |
| `standard_ia.provisioned.read_capacity_unit_per_hour` | yes | USD per RCU-hour | 0 < x < 100 |
| `standard_ia.on_demand.write_request_per_million` | yes | USD per million write request units | 0 < x < 100 |
| `standard_ia.on_demand.read_request_per_million` | yes | USD per million read request units | 0 < x < 100 |
| `standard_ia.storage.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |

## `ebs`

AWS offer: `AmazonEC2`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `snapshot.standard.gb_month_price` | yes (planned) | USD per GB-month stored, standard tier (EBS:SnapshotUsage) | 0 < x < 10 |
| `snapshot.archive.gb_month_price` | yes (planned) | USD per GB-month stored, archive tier (EBS:SnapshotArchiveStorage) | 0 < x < 10 |
| `snapshot.archive.retrieval_price_per_gb` | yes (planned) | USD per GB restored from the archive tier (EBS:SnapshotArchiveRetrieval) | 0 < x < 10 |
| `snapshot.archive.early_delete_gb_month_price` | yes (planned) | USD per GB-month of the 90-day archive minimum not served (EBS:SnapshotArchiveEarlyDelete) | 0 < x < 10 |
| `gp2.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `st1.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `sc1.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `io1.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `io1.iops_price_per_month` | yes | USD per provisioned IOPS-month, first tier | 0 < x < 10 |
| `io2.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `io2.iops_price_per_month` | yes | USD per provisioned IOPS-month, first tier | 0 < x < 10 |
| `gp3.gb_month_price` | yes | USD per GB-month | 0 < x < 10 |
| `gp3.baseline_iops` | yes | IOPS included (product constant) | 0 < x |
| `gp3.baseline_throughput_mbps` | yes | MiB/s included (product constant) | 0 < x |
| `gp3.iops_price_per_month` | yes | USD per provisioned IOPS-month above baseline | 0 < x < 10 |
| `gp3.throughput_price_per_mbps_month` | yes | USD per MiB/s-month above baseline | 0 < x < 10 |

## `ec2`

AWS offer: `AmazonEC2`.

Map of instance type to its Linux/Shared on-demand price. Every type AWS sells in the region. Other operating systems and tenancies are priced from the top-level platform_premiums.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |

## `ecs`

AWS offer: `AmazonECS`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `fargate.cpu_per_vcpu_hour` | yes | USD per vCPU-hour, Linux/x86 | 0 < x < 10 |
| `fargate.memory_per_gb_hour` | yes | USD per GB-hour, Linux/x86 | 0 < x < 10 |
| `fargate_spot.cpu_per_vcpu_hour` | yes | USD per vCPU-hour, Linux/x86 | 0 < x < 10 |
| `fargate_spot.memory_per_gb_hour` | yes | USD per GB-hour, Linux/x86 | 0 < x < 10 |

## `eks`

AWS offer: `AmazonEKS`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `cluster.hourly_price` | yes | USD per cluster-hour, standard support | 0 < x < 10 |

## `elasticache`

AWS offer: `AmazonElastiCache`.

Engine -> node type -> on-demand price. Redis prices come from Redis rows only (not Valkey).

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `redis.<key>.hourly_price` | yes | USD per hour | 0 < x < 100 |
| `memcached.<key>.hourly_price` | yes | USD per hour | 0 < x < 100 |

## `elb`

AWS offer: `AWSELB`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `application.hourly_price` | yes | USD per LB-hour | 0 < x < 10 |
| `application.lcu_hour_price` | yes | USD per LCU-hour | 0 < x < 10 |
| `network.hourly_price` | yes | USD per LB-hour | 0 < x < 10 |
| `network.nlcu_hour_price` | yes | USD per NLCU-hour | 0 < x < 10 |
| `gateway.hourly_price` | yes | USD per LB-hour | 0 < x < 10 |
| `gateway.glcu_hour_price` | yes | USD per GLCU-hour | 0 < x < 10 |

## `glue`

AWS offer: `AWSGlue`.

Spark ETL jobs, crawlers and the Data Catalog. The ETL rates are for Glue 5.1 and earlier; the lower -Gen2 rates of Glue 6.0 are not modelled.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `etl_per_dpu_hour` | yes | USD per DPU-hour, ETL-DPU-Hour | 0 < x < 10 |
| `etl_flex_per_dpu_hour` | yes | USD per DPU-hour, ETL-Flex-DPU-Hour | 0 < x < 10 |
| `crawler_per_dpu_hour` | yes | USD per DPU-hour, Crawler-DPU-Hour | 0 < x < 10 |
| `catalog.storage_per_100000_objects_month` | yes | USD per 100,000 objects per month, Catalog-Storage, before the free million objects | 0 < x < 10 |
| `catalog.requests_per_million` | yes | USD per million requests, Catalog-Request, before the free million requests | 0 < x < 10 |

## `kms`

AWS offer: `awskms`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `key_per_month` | yes | USD per customer-managed key-month | 0 < x < 10 |
| `requests_per_10000` | yes | USD per 10,000 symmetric requests | 0 < x < 10 |
| `asymmetric_requests_per_10000` | yes | USD per 10,000 RSA asymmetric requests | 0 < x < 10 |

## `lambda`

AWS offer: `AWSLambda`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `pricing.request_price_per_request` | yes | USD per request | 0 < x < 10 |
| `pricing.duration_price_per_gb_second` | yes | USD per GB-second, x86, first tier | 0 < x < 10 |
| `base_hourly_rates.<key>.hourly_price` | for `128`, `256`, `512`, `1024`, `2048`, `3072`, `4096` | USD per hour of execution at this memory size | 0 < x < 10 |

## `natgateway`

AWS offer: `AmazonEC2`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `hourly_price` | yes | USD per gateway-hour | 0 < x < 10 |
| `data_processing_per_gb` | yes | USD per GB processed | 0 < x < 10 |

## `opensearch`

AWS offer: `AmazonES`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `instance.<key>.hourly_price` | yes | USD per hour | 0 < x < 100 |
| `storage.gp3_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.gp2_gb_month` | yes | USD per GB-month | 0 < x < 10 |

## `rds`

AWS offer: `AmazonRDS`.

Engine -> DB instance class -> Single-AZ on-demand price. CURGen doubles it for Multi-AZ.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `mysql.<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |
| `postgres.<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |
| `mariadb.<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |
| `oracle-ee.<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |
| `sqlserver-ee.<key>.hourly_price` | yes | USD per hour | 0 < x < 1000 |
| `storage.gp2_per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.gp3_per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.gp3_per_iops_month` | yes | USD per IOPS-month above baseline | 0 < x < 10 |
| `storage.io1_per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.io1_per_iops_month` | yes | USD per provisioned IOPS-month | 0 < x < 10 |
| `storage.io2_per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.io2_per_iops_month` | yes | USD per provisioned IOPS-month | 0 < x < 10 |
| `storage.backup_per_gb_month` | yes | USD per GB-month of backup storage | 0 < x < 10 |
| `extended_support.mysql_yr1_yr2_per_vcpu_hour` | yes | USD per vCPU-hour, Year 1 and Year 2 | 0 < x < 10 |
| `extended_support.mysql_yr3_per_vcpu_hour` | yes | USD per vCPU-hour, Year 3 | 0 < x < 10 |
| `extended_support.postgres_yr1_yr2_per_vcpu_hour` | yes | USD per vCPU-hour, Year 1 and Year 2 | 0 < x < 10 |
| `extended_support.postgres_yr3_per_vcpu_hour` | yes | USD per vCPU-hour, Year 3 | 0 < x < 10 |
| `aurora.instances.<key>.hourly_price` | no (planned) | USD per instance-hour, Aurora Standard (InstanceUsage) | 0 < x < 1000 |
| `aurora.instances.<key>.io_optimized_hourly_price` | no (planned) | USD per instance-hour, Aurora I/O-Optimized (InstanceUsageIOOptimized) | 0 < x < 1000 |
| `aurora.instances.<key>.mysql_hourly_price` | no (planned) | USD per instance-hour, Aurora Standard, Aurora MySQL where it differs | 0 < x < 1000 |
| `aurora.instances.<key>.mysql_io_optimized_hourly_price` | no (planned) | USD per instance-hour, Aurora I/O-Optimized, Aurora MySQL where it differs | 0 < x < 1000 |
| `aurora.serverless_v2_per_acu_hour` | yes (planned) | USD per ACU-hour, Aurora Standard (Aurora:ServerlessV2Usage) | 0 < x < 10 |
| `aurora.serverless_v2_io_optimized_per_acu_hour` | yes (planned) | USD per ACU-hour, Aurora I/O-Optimized (Aurora:ServerlessV2IOOptimizedUsage) | 0 < x < 10 |
| `aurora.storage_per_gb_month` | yes (planned) | USD per GB-month, Aurora Standard (Aurora:StorageUsage) | 0 < x < 10 |
| `aurora.io_optimized_storage_per_gb_month` | yes (planned) | USD per GB-month, Aurora I/O-Optimized (Aurora:IO-OptimizedStorageUsage) | 0 < x < 10 |
| `aurora.io_requests_per_million` | yes (planned) | USD per million I/O requests, Aurora Standard only (Aurora:StorageIOUsage) | 0 < x < 10 |
| `aurora.backup_per_gb_month` | yes (planned) | USD per GB-month of backup storage, either configuration (Aurora:BackupUsage) | 0 < x < 10 |

## `redshift`

AWS offer: `AmazonRedshift`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `on_demand.<key>.hourly_price` | yes | USD per hour | 0 < x < 100 |

## `s3`

AWS offer: `AmazonS3`, `AWSDataTransfer`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `storage.STANDARD.per_gb_month` | yes | USD per GB-month, first tier | 0 < x < 10 |
| `storage.STANDARD.per_gb_month_above.<key>` | no |  | 0 < x |
| `storage.STANDARD_IA.per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.ONEZONE_IA.per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.GLACIER.per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.GLACIER_IR.per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.DEEP_ARCHIVE.per_gb_month` | yes | USD per GB-month | 0 < x < 10 |
| `storage.INTELLIGENT_TIERING.per_gb_month` | yes | USD per GB-month, first tier | 0 < x < 10 |
| `storage.INTELLIGENT_TIERING.per_gb_month_above.<key>` | no |  | 0 < x |
| `requests.put_per_1000` | yes | USD per 1,000 PUT/COPY/POST/LIST requests (S3 Standard) | 0 < x < 10 |
| `requests.get_per_1000` | yes | USD per 1,000 GET requests (S3 Standard) | 0 < x < 10 |
| `data_transfer.out_per_gb` | yes | USD per GB internet egress, first tier (0-10 TB) | 0 < x < 10 |
| `data_transfer.out_per_gb_above.<key>` | no |  | 0 < x |
| `retrieval.STANDARD_IA.per_gb` | yes | USD per GB retrieved, Retrieval-SIA | 0 < x < 10 |
| `retrieval.ONEZONE_IA.per_gb` | yes | USD per GB retrieved, Retrieval-ZIA | 0 < x < 10 |
| `retrieval.GLACIER_IR.per_gb` | yes | USD per GB retrieved, Retrieval-GIR | 0 < x < 10 |
| `retrieval.GLACIER.standard_per_gb` | yes | USD per GB retrieved, Standard-Retrieval-Bytes, operation RestoreObject | 0 < x < 10 |
| `early_delete.STANDARD_IA` | yes | USD per GB-month, EarlyDelete-SIA | 0 < x < 10 |
| `early_delete.ONEZONE_IA` | yes | USD per GB-month, EarlyDelete-ZIA | 0 < x < 10 |
| `early_delete.GLACIER_IR` | yes | USD per GB-month, EarlyDelete-GIR | 0 < x < 10 |
| `early_delete.GLACIER` | yes | USD per GB-month, EarlyDelete-ByteHrs | 0 < x < 10 |
| `intelligent_tiering.infrequent_access_per_gb_month` | yes | USD per GB-month, TimedStorage-INT-IA-ByteHrs | 0 < x < 10 |
| `intelligent_tiering.archive_instant_access_per_gb_month` | yes | USD per GB-month, TimedStorage-INT-AIA-ByteHrs | 0 < x < 10 |
| `intelligent_tiering.archive_access_per_gb_month` | yes | USD per GB-month, TimedStorage-INT-AA-ByteHrs | 0 < x < 10 |
| `intelligent_tiering.deep_archive_access_per_gb_month` | yes | USD per GB-month, TimedStorage-INT-DAA-ByteHrs | 0 < x < 10 |
| `intelligent_tiering.monitoring_per_1000_objects` | yes | USD per 1,000 monitored objects per month, Monitoring-Automation-INT | 0 < x < 10 |
| `lifecycle_transition.STANDARD_IA` | yes | USD per 1,000 transitions, Requests-Tier4, operation S3-SIATransition | 0 < x < 10 |
| `lifecycle_transition.ONEZONE_IA` | yes | USD per 1,000 transitions, Requests-Tier4, operation S3-ZIATransition | 0 < x < 10 |
| `lifecycle_transition.INTELLIGENT_TIERING` | yes | USD per 1,000 transitions, Requests-Tier4, operation S3-INTTransition | 0 < x < 10 |
| `lifecycle_transition.GLACIER_IR` | yes | USD per 1,000 transitions, Requests-Tier4, operation S3-GIRTransition | 0 < x < 10 |
| `lifecycle_transition.GLACIER` | yes | USD per 1,000 transitions, Requests-Tier3, operation S3-GlacierTransition | 0 < x < 10 |
| `lifecycle_transition.DEEP_ARCHIVE` | yes | USD per 1,000 transitions, Requests-Tier3, operation S3-GDATransition | 0 < x < 10 |

## `sagemaker`

AWS offer: `AmazonSageMaker`.

ML instance type -> on-demand instance rate, for a representative set of types. AWS usually charges one rate for every use of a type: hourly_price carries it, and is present only when the type is sold for all five uses at that rate. Otherwise the type has one key for each use it is sold for and no hourly_price, so a use without a rate is one AWS does not sell.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `<key>.hourly_price` | no | USD per instance-hour, every use | 0 < x < 1000 |
| `<key>.inference_hourly_price` | no | USD per instance-hour, Host:<type> | 0 < x < 1000 |
| `<key>.notebook_hourly_price` | no | USD per instance-hour, Notebk:<type> | 0 < x < 1000 |
| `<key>.training_hourly_price` | no | USD per instance-hour, Train:<type> | 0 < x < 1000 |
| `<key>.processing_hourly_price` | no | USD per instance-hour, Processing:<type> | 0 < x < 1000 |
| `<key>.transform_hourly_price` | no | USD per instance-hour, Tsform:<type> | 0 < x < 1000 |

## `secretsmanager`

AWS offer: `AWSSecretsManager`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `secret_per_month` | yes | USD per secret-month | 0 < x < 10 |
| `api_calls_per_10000` | yes | USD per 10,000 API calls | 0 < x < 10 |

## `sns`

AWS offer: `AmazonSNS`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `publish.standard_per_million` | yes | USD per million publish requests, first paid tier | 0 < x < 10 |
| `publish.fifo_per_million` | yes | USD per million FIFO publish requests (excludes payload charge) | 0 < x < 10 |

## `sqs`

AWS offer: `AWSQueueService`.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `standard.requests_per_million` | yes | USD per million requests, first paid tier | 0 < x < 10 |
| `fifo.requests_per_million` | yes | USD per million requests, first paid tier | 0 < x < 10 |

## `vpc`

AWS offer: `AmazonVPC`.

Public IPv4 addresses, interface VPC endpoints and Transit Gateway VPC attachments, from schema 2.10.0. Every key is a per-region rate from the AmazonVPC offer, listed in each region even where AWS charges the same everywhere; nothing here belongs in the global block. Each usage type below carries the offer's region prefix, including USE1- in us-east-1. Only rows whose location type is AWS Region count. NAT Gateway is its own service, because AWS bills it under AmazonEC2.

| Path | Required | Unit | Bounds |
|---|---|---|---|
| `public_ipv4.in_use_hourly_price` | yes (planned) | USD per address-hour, usage type PublicIPv4:InUseAddress, blank operation, single tier | 0 < x < 10 |
| `public_ipv4.idle_hourly_price` | yes (planned) | USD per address-hour, usage type PublicIPv4:IdleAddress, blank operation, single tier | 0 < x < 10 |
| `interface_endpoint.hourly_price` | yes (planned) | USD per endpoint-hour in each Availability Zone, usage type VpcEndpoint-Hours, operation VpcEndpoint, single tier | 0 < x < 10 |
| `interface_endpoint.data_processing_per_gb` | yes (planned) | USD per GB processed, usage type VpcEndpoint-Bytes, operation VpcEndpoint, first monthly volume tier | 0 < x < 10 |
| `interface_endpoint.data_processing_per_gb_above.<key>` | no (planned) |  | 0 < x |
| `transit_gateway.attachment_hourly_price` | yes (planned) | USD per attachment-hour, usage type TransitGateway-Hours, operation TransitGatewayVPC, single tier | 0 < x < 10 |
| `transit_gateway.data_processing_per_gb` | yes (planned) | USD per GB processed, usage type TransitGateway-Bytes, operation TransitGatewayVPC, single tier | 0 < x < 10 |
