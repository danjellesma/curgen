<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Scripted Event Actions

Every action a `scripted_events` entry may use — **145 in total** across 27 services.

Generated from `curgen.scenario.VALID_ACTIONS`, the same vocabulary the scenario loader validates against, so an action listed here cannot be rejected as invalid. Descriptions come from the docstring of the director method that implements the action. Every action here is asserted to have a dispatch branch in `FluxDirector._execute_scripted_event` by `tests/test_scenario_action_coverage.py`.

To use one:

```yaml
scripted_events:
  - hour: 12
    action: stop_instances
    count: 5
    selector: "instance_type=t3.micro"
```

Which resources an action applies to is chosen by its `selector`; see [selectors.md](selectors.md). The selector is **scoped to the action's target type** (the *Targets* column, from `curgen.director.targets.ACTION_TARGET_TYPES`) before `count` is applied, so `selector: all` on `update_ecs_services` means every ECS service, not every resource. *Creates* means the action takes no selector.

## API Gateway

| Action | Targets | Description |
|---|---|---|
| `create_api_gateways` | creates | Create a new API Gateway API. |
| `delete_api_gateways` | API Gateway | Delete an API Gateway API. |
| `update_api_gateways` | API Gateway | Update an API Gateway API configuration. |

## Athena

| Action | Targets | Description |
|---|---|---|
| `create_athena_capacity_reservations` | creates | Create a new Athena capacity reservation, billed per DPU-hour while active. |
| `create_athena_workgroups` | creates | Create a new Athena workgroup, billed for the data its queries scan. |
| `delete_athena_capacity_reservations` | Athena Capacity Reservation | Delete an Athena capacity reservation, which stops its DPU charge. |
| `delete_athena_workgroups` | Athena Workgroup | Delete an Athena workgroup. |
| `update_athena_capacity_reservations` | Athena Capacity Reservation | Change how many DPUs an Athena capacity reservation holds. |
| `update_athena_workgroups` | Athena Workgroup | Change how much data an Athena workgroup's queries scan. |

## bedrock

| Action | Targets | Description |
|---|---|---|
| `create_bedrock_endpoints` | creates | Create a new Bedrock model endpoint / application. |
| `delete_bedrock_endpoints` | Bedrock | Delete an Amazon Bedrock model endpoint. |
| `update_bedrock_endpoints` | Bedrock | Update a Bedrock endpoint's model, token throughput or caller. |

## capacity_reservations

| Action | Targets | Description |
|---|---|---|
| `cancel_capacity_reservations` | Capacity Reservation | Cancel an active reservation. Its instances keep running at the On-Demand rate. |
| `create_capacity_reservations` | creates | Create an open capacity reservation, active and billed at once. |
| `modify_capacity_reservations` | Capacity Reservation | Change how many instances an active reservation holds. |

## CloudFront

| Action | Targets | Description |
|---|---|---|
| `create_cloudfront_distributions` | creates | Create a new CloudFront distribution. |
| `delete_cloudfront_distributions` | Cloud Front Distribution | Delete a CloudFront distribution. |
| `disable_cloudfront_distributions` | Cloud Front Distribution | Disable a CloudFront distribution. |

## CloudWatch Metrics, Alarms and Dashboards

| Action | Targets | Description |
|---|---|---|
| `create_cloudwatch_alarms` | creates | Create a CloudWatch alarm. |
| `create_cloudwatch_dashboards` | creates | Create a CloudWatch dashboard, which belongs to an account but to no region. |
| `create_cloudwatch_metrics` | creates | Start publishing a group of custom metrics to a namespace. |
| `delete_cloudwatch_alarms` | Cloud Watch Alarm | Delete an alarm, returning whether it was active. |
| `delete_cloudwatch_dashboards` | Cloud Watch Dashboard | Delete a dashboard, returning whether it was active. |
| `delete_cloudwatch_metrics` | Cloud Watch Metric Group | Stop publishing a metric group, returning whether it was active. |
| `update_cloudwatch_alarms` | Cloud Watch Alarm | Change an alarm's resolution or the number of metrics it evaluates. |
| `update_cloudwatch_dashboards` | Cloud Watch Dashboard | Change how many metrics a dashboard shows. |
| `update_cloudwatch_metrics` | Cloud Watch Metric Group | Change how many metrics a group publishes or how many requests are made for it. |

## CloudWatch Logs

| Action | Targets | Description |
|---|---|---|
| `create_log_groups` | creates | Create a new CloudWatch Logs log group. |
| `delete_log_groups` | Cloud Watch Logs | Delete a CloudWatch Logs log group. |
| `update_log_group_retention` | Cloud Watch Logs | Update the retention policy of a CloudWatch Logs log group. |

## Commitments

| Action | Targets | Description |
|---|---|---|
| `exchange_reservation` | creates | Exchange convertible Reserved Instances for another configuration. |
| `expire_commitment` | creates | End a commitment early, by commitment id or by name. |
| `purchase_reserved_instance` | creates | Purchase a Reserved Instance and register it in the commitment ledger. |
| `purchase_savings_plan` | creates | Purchase a Savings Plan and register it in the commitment ledger. |

## DynamoDB

| Action | Targets | Description |
|---|---|---|
| `create_tables` | creates | Create a new DynamoDB table. |
| `delete_tables` | Dynamo DB | Delete a DynamoDB table. |
| `update_table_capacity` | Dynamo DB | Update the provisioned capacity of a DynamoDB table. |

## EBS

| Action | Targets | Description |
|---|---|---|
| `attach_volumes` | EBS | Attach an EBS volume to an EC2 instance. |
| `create_volumes` | creates | Create a new EBS volume. |
| `delete_volumes` | EBS | Delete an EBS volume. |
| `detach_volumes` | EBS | Detach an EBS volume from an EC2 instance. |
| `modify_volumes` | EBS | Modify an EBS volume's size, IOPS, or throughput. |

## EBS Snapshots

| Action | Targets | Description |
|---|---|---|
| `archive_snapshots` | EBS Snapshot | Move a standard-tier snapshot to the archive tier, which stores a full copy. |
| `create_snapshots` | EBS | Take a snapshot of a volume, complete and billed at once. |
| `delete_snapshots` | EBS Snapshot | Delete a snapshot, billing the rest of an archived one's minimum period once. |
| `restore_snapshots` | EBS Snapshot | Restore an archived snapshot to the standard tier, billing its retrieval once. |

## EC2

| Action | Targets | Description |
|---|---|---|
| `interrupt_spot_instances` | EC2 | Terminate a running Spot instance as a Spot interruption. |
| `launch_instances` | creates | Launch a new EC2 instance. |
| `modify_instance_type` | EC2 | Modify an EC2 instance's instance type while stopped. |
| `start_instances` | EC2 | Start a stopped EC2 instance. |
| `stop_instances` | EC2 | Stop a running EC2 instance. |
| `terminate_instances` | EC2 | Terminate an EC2 instance. |

## ECS

| Action | Targets | Description |
|---|---|---|
| `create_ecs_clusters` | creates | Create a new ECS cluster. |
| `create_ecs_services` | creates | Create a new ECS service. |
| `delete_ecs_clusters` | ECS Cluster | Delete an ECS cluster. |
| `delete_ecs_services` | ECS Service | Delete an ECS service. |
| `run_ecs_tasks` | creates | Run a standalone ECS task. |
| `stop_ecs_tasks` | ECS Task | Stop an ECS task. |
| `update_ecs_services` | ECS Service | Update an ECS service. |

## EKS

| Action | Targets | Description |
|---|---|---|
| `create_eks_clusters` | creates | Create a new EKS cluster. |
| `create_eks_nodegroups` | creates | Create a new EKS node group. |
| `delete_eks_clusters` | EKS Cluster | Delete an EKS cluster. |
| `delete_eks_nodegroups` | EKS Node Group | Delete an EKS node group. |
| `scale_eks_nodegroups` | EKS Node Group | Scale an EKS node group. |
| `update_eks_cluster_extended_support` | EKS Cluster | Set an EKS cluster's extended-support billing state. |

## ElastiCache

| Action | Targets | Description |
|---|---|---|
| `create_elasticache_clusters` | creates | Create a new ElastiCache cluster. |
| `delete_elasticache_clusters` | Elasti Cache | Delete an ElastiCache cluster. |
| `modify_elasticache_clusters` | Elasti Cache | Modify an ElastiCache cluster. |

## ELB

| Action | Targets | Description |
|---|---|---|
| `create_load_balancers` | creates | Create a new Elastic Load Balancer. |
| `delete_load_balancers` | ELB | Delete an Elastic Load Balancer. |
| `update_load_balancers` | ELB | Update a load balancer's LCU-hours (capacity units consumed per hour). |

## Glue

| Action | Targets | Description |
|---|---|---|
| `create_glue_catalogs` | creates | Create the Glue Data Catalog of an account in a region. |
| `create_glue_crawlers` | creates | Create a Glue crawler, billed per DPU-hour while it runs. |
| `create_glue_jobs` | creates | Create a Glue Spark job, billed per DPU-hour while it runs. |
| `delete_glue_catalogs` | Glue Catalog | Delete a Glue catalog. |
| `delete_glue_crawlers` | Glue Crawler | Delete a Glue crawler, which ends the charge for a run in progress. |
| `delete_glue_jobs` | Glue Job | Delete a Glue job, which ends the charge for a run in progress. |
| `update_glue_catalogs` | Glue Catalog | Change how much a Glue Data Catalog stores and serves. |
| `update_glue_crawlers` | Glue Crawler | Change a Glue crawler's settings, from the next run that starts. |
| `update_glue_jobs` | Glue Job | Change a Glue job's settings, from the next run that starts. |

## KMS

| Action | Targets | Description |
|---|---|---|
| `cancel_kms_key_deletions` | KMS Key | Cancel a scheduled KMS key deletion. |
| `create_kms_keys` | creates | Create a new KMS key. |
| `delete_kms_keys` | KMS Key | Schedule a KMS key for deletion. |

## Lambda

| Action | Targets | Description |
|---|---|---|
| `create_functions` | creates | Create a new Lambda function. |
| `delete_functions` | Lambda | Delete a Lambda function. |
| `invoke_functions` | Lambda | Set a Lambda function's hourly invocation rate and optional average duration. |

## NAT Gateway

| Action | Targets | Description |
|---|---|---|
| `create_nat_gateways` | creates | Create a new NAT Gateway. |
| `delete_nat_gateways` | NAT Gateway | Delete a NAT Gateway. |
| `update_nat_gateways` | NAT Gateway | Update a NAT Gateway's data processed volume. |

## OpenSearch

| Action | Targets | Description |
|---|---|---|
| `create_opensearch_domains` | creates | Create a new OpenSearch domain. |
| `delete_opensearch_domains` | Open Search | Delete an OpenSearch domain. |
| `update_opensearch_domains` | Open Search | Update an OpenSearch domain configuration. |

## RDS

| Action | Targets | Description |
|---|---|---|
| `add_aurora_readers` | Aurora Cluster | Add readers to an Aurora cluster. |
| `create_aurora_clusters` | creates | Create an Aurora cluster with its writer and any readers. |
| `create_rds_instances` | creates | Create a new RDS database instance. |
| `delete_aurora_clusters` | Aurora Cluster | Delete an Aurora cluster and all of its instances. |
| `delete_rds_instances` | RDS | Delete an RDS database instance. |
| `remove_aurora_readers` | Aurora Cluster | Delete an Aurora cluster's newest readers. The writer always stays. |
| `start_aurora_clusters` | Aurora Cluster | Start a stopped Aurora cluster and all of its instances. |
| `start_rds_instances` | RDS | Start a stopped RDS database instance. |
| `stop_aurora_clusters` | Aurora Cluster | Stop an Aurora cluster and all of its instances. |
| `stop_rds_instances` | RDS | Stop an RDS database instance. |
| `update_aurora_clusters` | Aurora Cluster | Change an Aurora cluster's storage configuration or usage. |
| `update_aurora_instances` | Aurora Instance | Change the average capacity an Aurora Serverless v2 instance uses. |
| `update_rds_extended_support` | RDS | Set an RDS instance's extended-support billing state. |

## Redshift

| Action | Targets | Description |
|---|---|---|
| `create_redshift_clusters` | creates | Create a new Redshift cluster. |
| `delete_redshift_clusters` | Redshift | Delete a Redshift cluster. |
| `pause_redshift_clusters` | Redshift | Pause a Redshift cluster. |
| `resume_redshift_clusters` | Redshift | Resume a paused Redshift cluster. |

## S3

| Action | Targets | Description |
|---|---|---|
| `create_s3_buckets` | creates | Create a new S3 bucket. |
| `delete_s3_buckets` | S3Bucket | Delete an S3 bucket. |
| `transition_s3_buckets` | S3Bucket | Move a bucket's objects to another storage class with a lifecycle transition. |
| `update_s3_bucket_access` | S3Bucket | Change how much is read from a cold bucket, or how Intelligent-Tiering divides one. |
| `update_s3_bucket_storage` | S3Bucket | Update storage metrics for an S3 bucket. |

## SageMaker

| Action | Targets | Description |
|---|---|---|
| `create_sagemaker_endpoints` | creates | Create a real-time inference endpoint. |
| `create_sagemaker_jobs` | creates | Create a training, processing or batch transform job. |
| `create_sagemaker_notebooks` | creates | Create a notebook instance, which bills while it is in service. |
| `delete_sagemaker_endpoints` | Sage Maker Endpoint | Delete an endpoint, which ends its billing. |
| `delete_sagemaker_notebooks` | Sage Maker Notebook | Delete a stopped notebook instance. AWS refuses while it is running. |
| `start_sagemaker_notebooks` | Sage Maker Notebook | Start a stopped notebook instance. |
| `stop_sagemaker_jobs` | Sage Maker Job | Stop a running job before its duration is up, which ends its billing. |
| `stop_sagemaker_notebooks` | Sage Maker Notebook | Stop a notebook instance, which ends its instance-hour billing. |
| `update_sagemaker_endpoints` | Sage Maker Endpoint | Move an endpoint to another instance type or count. |
| `update_sagemaker_notebooks` | Sage Maker Notebook | Change a stopped notebook instance's type. |

## Secrets Manager

| Action | Targets | Description |
|---|---|---|
| `create_secrets` | creates | Create a new Secrets Manager secret. |
| `delete_secrets` | Secrets Manager | Delete a Secrets Manager secret. |
| `update_secrets` | Secrets Manager | Update a Secrets Manager secret's usage volume. |

## SNS

| Action | Targets | Description |
|---|---|---|
| `create_sns_topics` | creates | Create a new SNS topic. |
| `delete_sns_topics` | SNS Topic | Delete an SNS topic. |
| `update_sns_topics` | SNS Topic | Update an SNS topic's usage-volume attribute. |

## SQS

| Action | Targets | Description |
|---|---|---|
| `create_sqs_queues` | creates | Create a new SQS queue. |
| `delete_sqs_queues` | SQS Queue | Delete an SQS queue. |
| `update_sqs_queues` | SQS Queue | Update an SQS queue's usage-volume attribute. |

## Amazon VPC

| Action | Targets | Description |
|---|---|---|
| `create_public_ipv4_addresses` | creates | Allocate a public IPv4 address as an Elastic IP address. |
| `create_transit_gateway_attachments` | creates | Attach a VPC to a Transit Gateway. |
| `create_transit_gateways` | creates | Create a Transit Gateway. It bills nothing until a VPC is attached to it. |
| `create_vpc_endpoints` | creates | Create an interface VPC endpoint. |
| `delete_public_ipv4_addresses` | Public IPv4 Address | Release a public IPv4 address. |
| `delete_transit_gateway_attachments` | Transit Gateway Attachment | Detach a VPC from its Transit Gateway. |
| `delete_transit_gateways` | Transit Gateway | Delete a Transit Gateway that has no attachments left. |
| `delete_vpc_endpoints` | VPC Endpoint | Delete an interface VPC endpoint. |
| `update_public_ipv4_addresses` | Public IPv4 Address | Put a public IPv4 address to use, or leave it idle. |
| `update_transit_gateway_attachments` | Transit Gateway Attachment | Change how much data an attached VPC sends. |
| `update_vpc_endpoints` | VPC Endpoint | Change how many Availability Zones an endpoint is in, or the data it processes. |

## All services

| Action | Targets | Description |
|---|---|---|
| `modify_tags` | any | Modify tags on a resource. |

## Unknown actions fail loudly

An unrecognised `action`, an unrecognised selector key, or an event scheduled at or past `simulation.duration_hours` is **rejected when the scenario loads**, not silently skipped. A selector that parses but matches nothing is the different case: the run still succeeds, and the miss is recorded in `manifest.json` under `diagnostics.zero_match_events`. A selected resource the action declines to change (wrong state, or a `PAY_PER_REQUEST` table for `update_table_capacity`) is recorded under `diagnostics.refused_actions`. Pass `--strict` to turn either into exit code 3.
