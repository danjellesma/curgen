"""Which resource type each selecting scripted-event action operates on.

A selector filters *every* live resource, so before this table existed
``update_ecs_services`` with ``selector: all, count: 15`` took the 15 lowest-ID
resources of any service, and the ECS method then refused the non-ECS ones --
341 refused targets in ``scale/large_multi_service``. The
dispatcher now narrows to the action's type *before* truncating to ``count``.

Every action that calls ``_select_for_event`` must have an entry; a missing one
raises ``KeyError`` at dispatch, and ``tests/test_selector_type_scoping.py``
exercises every action in ``VALID_ACTIONS`` so that cannot reach a release.
``None`` means the action applies to any resource type.
"""

from __future__ import annotations

from curgen.models import (
    APIGatewayResource,
    AthenaCapacityReservationResource,
    AthenaWorkgroupResource,
    AuroraClusterResource,
    AuroraInstanceResource,
    BedrockResource,
    CapacityReservationResource,
    CloudFrontDistributionResource,
    CloudWatchAlarmResource,
    CloudWatchDashboardResource,
    CloudWatchLogsResource,
    CloudWatchMetricGroupResource,
    DynamoDBResource,
    EBSResource,
    EBSSnapshotResource,
    EC2Resource,
    ECSClusterResource,
    ECSServiceResource,
    ECSTaskResource,
    EKSClusterResource,
    EKSNodeGroupResource,
    ElastiCacheResource,
    ELBResource,
    GlueCatalogResource,
    GlueCrawlerResource,
    GlueJobResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    OpenSearchResource,
    PublicIPv4AddressResource,
    RDSResource,
    RedshiftResource,
    Resource,
    S3BucketResource,
    SageMakerEndpointResource,
    SageMakerJobResource,
    SageMakerNotebookResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
    TransitGatewayAttachmentResource,
    TransitGatewayResource,
    VPCEndpointResource,
)

ACTION_TARGET_TYPES: dict[str, type[Resource] | None] = {
    # Type-agnostic
    "modify_tags": None,
    # EC2
    "terminate_instances": EC2Resource,
    "interrupt_spot_instances": EC2Resource,
    "stop_instances": EC2Resource,
    "start_instances": EC2Resource,
    "modify_instance_type": EC2Resource,
    # EC2 capacity reservations
    "modify_capacity_reservations": CapacityReservationResource,
    "cancel_capacity_reservations": CapacityReservationResource,
    # ELB
    "delete_load_balancers": ELBResource,
    "update_load_balancers": ELBResource,
    # EBS
    "delete_volumes": EBSResource,
    "attach_volumes": EBSResource,
    "detach_volumes": EBSResource,
    "modify_volumes": EBSResource,
    "create_snapshots": EBSResource,
    "archive_snapshots": EBSSnapshotResource,
    "restore_snapshots": EBSSnapshotResource,
    "delete_snapshots": EBSSnapshotResource,
    # Lambda
    "delete_functions": LambdaResource,
    "invoke_functions": LambdaResource,
    # DynamoDB
    "delete_tables": DynamoDBResource,
    "update_table_capacity": DynamoDBResource,
    # RDS
    "delete_rds_instances": RDSResource,
    "stop_rds_instances": RDSResource,
    "start_rds_instances": RDSResource,
    "update_rds_extended_support": RDSResource,
    # Aurora
    "delete_aurora_clusters": AuroraClusterResource,
    "stop_aurora_clusters": AuroraClusterResource,
    "start_aurora_clusters": AuroraClusterResource,
    "update_aurora_clusters": AuroraClusterResource,
    "add_aurora_readers": AuroraClusterResource,
    "remove_aurora_readers": AuroraClusterResource,
    "update_aurora_instances": AuroraInstanceResource,
    # EKS
    "delete_eks_clusters": EKSClusterResource,
    "update_eks_cluster_extended_support": EKSClusterResource,
    "delete_eks_nodegroups": EKSNodeGroupResource,
    "scale_eks_nodegroups": EKSNodeGroupResource,
    # ECS
    "delete_ecs_clusters": ECSClusterResource,
    "delete_ecs_services": ECSServiceResource,
    "update_ecs_services": ECSServiceResource,
    "stop_ecs_tasks": ECSTaskResource,
    # ElastiCache
    "delete_elasticache_clusters": ElastiCacheResource,
    "modify_elasticache_clusters": ElastiCacheResource,
    # OpenSearch
    "delete_opensearch_domains": OpenSearchResource,
    "update_opensearch_domains": OpenSearchResource,
    # S3
    "delete_s3_buckets": S3BucketResource,
    "update_s3_bucket_storage": S3BucketResource,
    "update_s3_bucket_access": S3BucketResource,
    "transition_s3_buckets": S3BucketResource,
    # SQS
    "delete_sqs_queues": SQSQueueResource,
    "update_sqs_queues": SQSQueueResource,
    # SNS
    "delete_sns_topics": SNSTopicResource,
    "update_sns_topics": SNSTopicResource,
    # NAT Gateway
    "delete_nat_gateways": NATGatewayResource,
    "update_nat_gateways": NATGatewayResource,
    # Amazon VPC
    "delete_public_ipv4_addresses": PublicIPv4AddressResource,
    "update_public_ipv4_addresses": PublicIPv4AddressResource,
    "delete_vpc_endpoints": VPCEndpointResource,
    "update_vpc_endpoints": VPCEndpointResource,
    "delete_transit_gateways": TransitGatewayResource,
    "delete_transit_gateway_attachments": TransitGatewayAttachmentResource,
    "update_transit_gateway_attachments": TransitGatewayAttachmentResource,
    # CloudWatch Logs
    "delete_log_groups": CloudWatchLogsResource,
    "update_log_group_retention": CloudWatchLogsResource,
    # CloudWatch metrics, alarms and dashboards
    "update_cloudwatch_metrics": CloudWatchMetricGroupResource,
    "delete_cloudwatch_metrics": CloudWatchMetricGroupResource,
    "update_cloudwatch_alarms": CloudWatchAlarmResource,
    "delete_cloudwatch_alarms": CloudWatchAlarmResource,
    "update_cloudwatch_dashboards": CloudWatchDashboardResource,
    "delete_cloudwatch_dashboards": CloudWatchDashboardResource,
    # API Gateway
    "delete_api_gateways": APIGatewayResource,
    "update_api_gateways": APIGatewayResource,
    # CloudFront
    "delete_cloudfront_distributions": CloudFrontDistributionResource,
    "disable_cloudfront_distributions": CloudFrontDistributionResource,
    # Secrets Manager
    "delete_secrets": SecretsManagerResource,
    "update_secrets": SecretsManagerResource,
    # KMS
    "delete_kms_keys": KMSKeyResource,
    "cancel_kms_key_deletions": KMSKeyResource,
    # Redshift
    "delete_redshift_clusters": RedshiftResource,
    "pause_redshift_clusters": RedshiftResource,
    "resume_redshift_clusters": RedshiftResource,
    # Amazon Bedrock
    "delete_bedrock_endpoints": BedrockResource,
    "update_bedrock_endpoints": BedrockResource,
    # Amazon SageMaker
    "delete_sagemaker_endpoints": SageMakerEndpointResource,
    "update_sagemaker_endpoints": SageMakerEndpointResource,
    "delete_sagemaker_notebooks": SageMakerNotebookResource,
    "stop_sagemaker_notebooks": SageMakerNotebookResource,
    "start_sagemaker_notebooks": SageMakerNotebookResource,
    "update_sagemaker_notebooks": SageMakerNotebookResource,
    "stop_sagemaker_jobs": SageMakerJobResource,
    # Amazon Athena
    "delete_athena_workgroups": AthenaWorkgroupResource,
    "update_athena_workgroups": AthenaWorkgroupResource,
    "delete_athena_capacity_reservations": AthenaCapacityReservationResource,
    "update_athena_capacity_reservations": AthenaCapacityReservationResource,
    # AWS Glue
    "delete_glue_jobs": GlueJobResource,
    "update_glue_jobs": GlueJobResource,
    "delete_glue_crawlers": GlueCrawlerResource,
    "update_glue_crawlers": GlueCrawlerResource,
    "delete_glue_catalogs": GlueCatalogResource,
    "update_glue_catalogs": GlueCatalogResource,
}
