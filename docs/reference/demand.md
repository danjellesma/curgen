<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Demand Inventory

Which metered usage dimensions the demand process varies and which it leaves flat — **19 variable resource types** (27 metered attributes) and **25 fixed resource types**.

Generated from `curgen.demand.DEMAND_VARIABLE_SERVICES`, `curgen.demand.DEMAND_FIXED_SERVICES` and `curgen.director.demand.DEMAND_ATTRIBUTES`. "Variable" means the demand curve is on by default and mutates the listed attribute's **quantity** before an hour is rendered, never its rate, so CUR 2.0, FOCUS and ground truth all see the same interval ledger. A "full curve" attribute follows the weekly/business-hours curve and daily noise; a "damped" attribute follows it at half the swing, because capacity autoscales without matching load; a "storage growth" attribute accumulates once per UTC day instead of following the working week. A fixed resource type keeps whatever value its create or update path gave it. Cadence and the other demand settings are described in [`docs/scenarios.md`](../scenarios.md#demand).

## Variable resource types

| Resource type | Metered attribute | Kind |
|---|---|---|
| `apigateway` | `monthly_requests` | full curve |
| `athena_workgroup` | `monthly_tb_scanned` | full curve |
| `bedrock` | `hourly_input_tokens` | full curve |
| `bedrock` | `hourly_output_tokens` | full curve |
| `bedrock` | `hourly_cache_read_tokens` | full curve |
| `bedrock` | `hourly_cache_write_tokens` | full curve |
| `cloudfront` | `monthly_requests` | full curve |
| `cloudfront` | `data_transfer_gb` | full curve |
| `cloudwatchlogs` | `ingested_bytes_per_month` | full curve |
| `cloudwatchlogs` | `stored_bytes` | storage growth |
| `dynamodb` | `read_capacity_units` | damped |
| `dynamodb` | `write_capacity_units` | damped |
| `ecs_service` | `desired_count` | damped |
| `ecs_service` | `running_count` | damped |
| `eks_nodegroup` | `desired_size` | damped |
| `elb` | `lcu_hours` | full curve |
| `glue_catalog` | `monthly_requests` | full curve |
| `glue_catalog` | `stored_objects` | storage growth |
| `kms` | `monthly_requests` | full curve |
| `lambda` | `invocations_per_hour` | full curve |
| `natgateway` | `data_processed_gb` | full curve |
| `s3` | `storage_bytes` | storage growth |
| `secretsmanager` | `monthly_api_calls` | full curve |
| `sns` | `monthly_notifications` | full curve |
| `sqs` | `monthly_requests` | full curve |
| `transit_gateway_attachment` | `gb_per_hour` | full curve |
| `vpc_endpoint` | `gb_per_hour` | full curve |

Fixed-fee components of a variable resource type — the ELB and NAT gateway hourly fees, the KMS key monthly fee, Secrets Manager's per-secret fee, AWS Support and every RI/SP row — also stay flat; only the metered attributes above move.

## Fixed resource types

| Resource type | Reason it stays flat |
|---|---|
| `athena_capacity_reservation` | Fixed DPU count billed per hour while the reservation is active, whatever the queries using it do. |
| `aurora_cluster` | Storage, I/O requests and backup stay at the values the scenario declares, until update_aurora_clusters changes them. |
| `aurora_instance` | Fixed instance class per hour, or the average ACUs the scenario declares for Serverless v2. |
| `capacity_reservation` | Fixed instance count; the running instances that fill it decide what is unused. |
| `cloudwatch_alarm` | Fixed monthly fee for each metric an alarm evaluates. |
| `cloudwatch_dashboard` | Fixed monthly fee per dashboard. |
| `cloudwatch_metrics` | The scenario sets the metric count and the API request volumes, which follow how often agents publish and tools poll rather than how busy the workload is. |
| `data_transfer` | Billed per GB from the declared traffic flow's gb_per_hour, which the flow and its pattern already drive. |
| `ebs` | Fixed volume size, IOPS and throughput; billed per GB-month with no request-volume attribute. |
| `ebs_snapshot` | Fixed stored size; snapshot, archive, restore and delete events are what change it. |
| `ec2` | Already driven by fleet events and patterns; the bill is a fixed per-hour instance rate with no metered usage attribute. |
| `ecs_cluster` | Billing container only: the cluster itself has no priced usage, only its services and tasks do. |
| `ecs_task` | Fixed vCPU and memory per task billed at a flat Fargate rate; a service's task count is what varies (ecs_service). |
| `eks_cluster` | Flat hourly cluster fee, plus a fixed extended-support surcharge; no metered usage dimension. |
| `elasticache` | Fixed node count and node type billed per hour; no request-volume dimension is modelled. |
| `glue_crawler` | Runs on its declared schedule, for a fixed length and DPU count; it bills only the hours it runs. |
| `glue_job` | Runs on its declared schedule, for a fixed length and DPU count; it bills only the hours it runs. |
| `opensearch` | Fixed instance count, instance types and EBS volume size billed per hour; no request-volume dimension is modelled. |
| `public_ipv4` | Flat hourly fee per address, in use or idle; no metered usage dimension. |
| `rds` | Fixed instance class, multi-AZ flag and allocated storage billed per hour, with a flat extended-support surcharge; no request-volume dimension is modelled. |
| `redshift` | Fixed node count and node type billed per hour; no request-volume dimension is modelled. |
| `sagemaker_endpoint` | Fixed instance count and type billed per hour whether or not requests arrive; endpoint auto scaling is not modelled. |
| `sagemaker_job` | Fixed instance count, type and duration; a job runs for its declared hours. |
| `sagemaker_notebook` | One instance billed per hour while it runs; no metered usage attribute. |
| `transit_gateway` | Nothing of its own is priced; AWS bills its attachments, which are varied (transit_gateway_attachment). |
