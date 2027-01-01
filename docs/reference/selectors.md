<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Selector Keys

Every non-tag selector key understood by `_matches_selector` — **112 in total**. A selector is a comma-separated list of `key=value` pairs; a resource must match every pair to be selected.

```
selector: "instance_type=t3.micro,state=running"
```

Generated from `curgen.selector.VALID_SELECTOR_KEYS`, the same set the scenario loader validates against, so an unknown key is rejected at load time with a did-you-mean suggestion rather than silently matching nothing.

Tag selectors use a separate `tag:<key>=<value>` form and are **not** in this vocabulary — tag keys are arbitrary user data.

| Key | Matches on |
|---|---|
| `address_status` | Public IPv4 Address |
| `alarm_name` | Cloud Watch Alarm |
| `alarm_type` | Cloud Watch Alarm |
| `alias` | KMS Key |
| `ami_type` | EKS Node Group |
| `api_id` | API Gateway |
| `api_name` | API Gateway |
| `api_state` | API Gateway |
| `api_type` | API Gateway |
| `aurora_state` | Aurora Cluster, Aurora Instance |
| `bedrock_state` | Bedrock |
| `billing_mode` | Dynamo DB |
| `bucket_name` | S3Bucket |
| `capacity_reservation_id` | Capacity Reservation |
| `catalog_state` | Glue Catalog |
| `cloudfront_state` | Cloud Front Distribution |
| `cloudwatch_state` | Cloud Watch Alarm, Cloud Watch Dashboard, Cloud Watch Metric Group |
| `cluster_identifier` | Redshift |
| `cluster_name` | ECS Cluster, ECS Service, ECS Task, EKS Cluster, EKS Node Group |
| `connectivity_type` | NAT Gateway |
| `crawler_name` | Glue Crawler |
| `crawler_state` | Glue Crawler |
| `dashboard_name` | Cloud Watch Dashboard |
| `db_cluster_identifier` | Aurora Cluster, Aurora Instance |
| `db_instance_class` | Aurora Instance, RDS |
| `db_instance_identifier` | Aurora Instance, RDS |
| `distribution_id` | Cloud Front Distribution |
| `domain_name` | Cloud Front Distribution, Open Search |
| `dpus` | Athena Capacity Reservation, Glue Crawler, Glue Job |
| `ebs_state` | EBS |
| `ecs_state` | ECS Cluster, ECS Service, ECS Task |
| `eks_state` | EKS Cluster, EKS Node Group |
| `enabled` | Cloud Front Distribution |
| `endpoint_name` | Bedrock, Sage Maker Endpoint |
| `endpoint_service` | VPC Endpoint |
| `endpoint_type` | API Gateway |
| `engine` | Aurora Cluster, Aurora Instance, Elasti Cache, RDS |
| `engine_version` | Elasti Cache, Open Search, RDS |
| `execution_class` | Glue Job |
| `fifo_queue` | SQS Queue |
| `fifo_topic` | SNS Topic |
| `function_name` | Lambda |
| `instance_role` | Aurora Instance |
| `instance_type` | Capacity Reservation, EC2, Open Search, Sage Maker Endpoint, Sage Maker Job, Sage Maker Notebook |
| `job_name` | Glue Job, Sage Maker Job |
| `job_state` | Glue Job |
| `job_type` | Sage Maker Job |
| `key_id` | KMS Key |
| `key_spec` | KMS Key |
| `key_usage` | KMS Key |
| `kms_key_id` | Cloud Watch Logs, Secrets Manager |
| `kms_state` | KMS Key |
| `kubernetes_version` | EKS Cluster |
| `launch_type` | ECS Service, ECS Task |
| `lb_type` | ELB |
| `log_group_name` | Cloud Watch Logs |
| `logs_state` | Cloud Watch Logs |
| `memory_mb` | Lambda |
| `metric_namespace` | Cloud Watch Metric Group |
| `model_id` | Bedrock |
| `monthly_requests` | API Gateway, Cloud Front Distribution, Cloud Watch Metric Group, Glue Catalog, KMS Key, SQS Queue |
| `multi_az` | RDS |
| `nat_gateway_id` | NAT Gateway |
| `nat_state` | NAT Gateway |
| `node_type` | Elasti Cache, Redshift |
| `nodegroup_name` | EKS Node Group |
| `notebook_name` | Sage Maker Notebook |
| `opensearch_state` | Open Search |
| `operating_system` | Capacity Reservation, EC2 |
| `origin_domain` | Cloud Front Distribution |
| `price_class` | Cloud Front Distribution |
| `provider` | Bedrock |
| `purchase_option` | EC2 |
| `queue_name` | SQS Queue |
| `rds_state` | RDS |
| `redshift_state` | Redshift |
| `reservation_name` | Athena Capacity Reservation |
| `reservation_state` | Athena Capacity Reservation |
| `resource_type` | , API Gateway, Athena Capacity Reservation, Athena Workgroup, Aurora Cluster, Aurora Instance, Bedrock, Capacity Reservation, Cloud Front Distribution, Cloud Watch Alarm, Cloud Watch Dashboard, Cloud Watch Logs, Cloud Watch Metric Group, Dynamo DB, EBS, EBS Snapshot, EC2, ECS Cluster, ECS Service, ECS Task, EKS Cluster, EKS Node Group, ELB, Elasti Cache, Glue Catalog, Glue Crawler, Glue Job, KMS Key, Lambda, NAT Gateway, Open Search, Public IPv4 Address, RDS, Redshift, S3Bucket, SNS Topic, SQS Queue, Sage Maker Endpoint, Sage Maker Job, Sage Maker Notebook, Secrets Manager, Transit Gateway, Transit Gateway Attachment, VPC Endpoint |
| `retention_days` | Cloud Watch Logs |
| `rotation_enabled` | Secrets Manager |
| `runtime` | Lambda |
| `s3_state` | S3Bucket |
| `sagemaker_state` | Sage Maker Endpoint, Sage Maker Job, Sage Maker Notebook |
| `scheme` | ELB |
| `secret_name` | Secrets Manager |
| `secrets_state` | Secrets Manager |
| `service_name` | ECS Service |
| `snapshot_id` | EBS Snapshot |
| `sns_state` | SNS Topic |
| `source_volume_deleted` | EBS Snapshot |
| `source_volume_id` | EBS Snapshot |
| `source_volume_name` | EBS Snapshot |
| `sqs_state` | SQS Queue |
| `state` | , API Gateway, Athena Capacity Reservation, Athena Workgroup, Aurora Cluster, Aurora Instance, Bedrock, Capacity Reservation, Cloud Front Distribution, Cloud Watch Alarm, Cloud Watch Dashboard, Cloud Watch Logs, Cloud Watch Metric Group, Dynamo DB, EBS, EBS Snapshot, EC2, ECS Cluster, ECS Service, ECS Task, EKS Cluster, EKS Node Group, ELB, Elasti Cache, Glue Catalog, Glue Crawler, Glue Job, KMS Key, Lambda, NAT Gateway, Open Search, Public IPv4 Address, RDS, Redshift, S3Bucket, SNS Topic, SQS Queue, Sage Maker Endpoint, Sage Maker Job, Sage Maker Notebook, Secrets Manager, Transit Gateway, Transit Gateway Attachment, VPC Endpoint |
| `storage_class` | S3Bucket |
| `storage_tier` | EBS Snapshot |
| `storage_type` | Aurora Cluster, Aurora Instance, RDS |
| `subnet_id` | NAT Gateway |
| `table_class` | Dynamo DB |
| `table_name` | Dynamo DB |
| `task_definition` | ECS Service, ECS Task |
| `tenancy` | Capacity Reservation, EC2 |
| `tier` | Bedrock |
| `topic_name` | SNS Topic |
| `transit_gateway_id` | Transit Gateway, Transit Gateway Attachment |
| `transit_gateway_name` | Transit Gateway, Transit Gateway Attachment |
| `versioning_enabled` | S3Bucket |
| `volume_type` | EBS |
| `vpc_id` | NAT Gateway, Transit Gateway Attachment, VPC Endpoint |
| `workgroup_name` | Athena Workgroup |
| `workgroup_state` | Athena Workgroup |

## Generic keys

`all`, `tag:<key>=<value>`, `state=<state>` and `resource_type=<service>` work against every service. Everything else is service-specific — `instance_type` is an EC2 field, `runtime` is Lambda's, and so on.
