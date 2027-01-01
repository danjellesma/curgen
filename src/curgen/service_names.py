"""How CURGen's short service names and resource types map to CUR 2.0 product codes."""

from __future__ import annotations

#: CURGen short service name to CUR 2.0 ``line_item_product_code``.
SERVICE_PRODUCT_CODES: dict[str, str] = {
    "ec2": "AmazonEC2",
    "ebs": "AmazonEC2",
    "nat_gateway": "AmazonEC2",
    "data_transfer": "AmazonEC2",
    "elb": "AWSELB",
    "lambda": "AWSLambda",
    "dynamodb": "AmazonDynamoDB",
    "eks": "AmazonEKS",
    "ecs": "AmazonECS",
    "elasticache": "AmazonElastiCache",
    "redshift": "AmazonRedshift",
    "opensearch": "AmazonES",
    "rds": "AmazonRDS",
    "sqs": "AWSQueueService",
    "sns": "AmazonSNS",
    "s3": "AmazonS3",
    "cloudwatch": "AmazonCloudWatch",
    "cloudwatch_logs": "AmazonCloudWatch",
    "cloudfront": "AmazonCloudFront",
    "kms": "awskms",
    "api_gateway": "AmazonApiGateway",
    "secrets_manager": "AWSSecretsManager",
    "bedrock": "AmazonBedrock",
    "sagemaker": "AmazonSageMaker",
    "athena": "AmazonAthena",
    "glue": "AWSGlue",
    "vpc": "AmazonVPC",
}

#: Resource types whose name is not already the short service name.
_RESOURCE_TYPE_SERVICES: dict[str, str] = {
    "capacity_reservation": "ec2",
    "aurora_cluster": "rds",
    "aurora_instance": "rds",
    "ebs_snapshot": "ebs",
    "natgateway": "nat_gateway",
    "cloudwatch_alarm": "cloudwatch",
    "cloudwatch_dashboard": "cloudwatch",
    "cloudwatch_metrics": "cloudwatch",
    "cloudwatchlogs": "cloudwatch_logs",
    "apigateway": "api_gateway",
    "secretsmanager": "secrets_manager",
    "eks_cluster": "eks",
    "eks_nodegroup": "eks",
    "ecs_cluster": "ecs",
    "ecs_service": "ecs",
    "ecs_task": "ecs",
    "sagemaker_endpoint": "sagemaker",
    "sagemaker_notebook": "sagemaker",
    "sagemaker_job": "sagemaker",
    "athena_workgroup": "athena",
    "athena_capacity_reservation": "athena",
    "glue_job": "glue",
    "glue_crawler": "glue",
    "glue_catalog": "glue",
    "public_ipv4": "vpc",
    "vpc_endpoint": "vpc",
    "transit_gateway": "vpc",
    "transit_gateway_attachment": "vpc",
}

#: Resource types AWS neither names nor tags: their rows carry no resource ID and no tags.
UNIDENTIFIED_RESOURCE_TYPES: frozenset[str] = frozenset({"cloudwatch_metrics"})


def service_for_resource_type(resource_type: str) -> str:
    """Return the short service name of a resource type."""
    return _RESOURCE_TYPE_SERVICES.get(resource_type, resource_type)


def product_code_for_resource_type(resource_type: str) -> str:
    """Return the CUR 2.0 product code a resource type's usage bills under."""
    if resource_type == "eks_nodegroup":
        # Worker nodes are EC2 instances; only the control plane bills as EKS.
        return "AmazonEC2"
    return SERVICE_PRODUCT_CODES[service_for_resource_type(resource_type)]


def pricing_service_for_resource_type(resource_type: str) -> str:
    """Return the service whose discounts and commitments apply to a resource type.

    That is the resource type itself, except for types that bill as part of another service.
    An EC2 capacity reservation's unused capacity is EC2 usage to a Reserved Instance, a
    Savings Plan or a service discount. An EBS snapshot takes the EBS discount, and Aurora
    clusters and instances are RDS usage.
    """
    if resource_type in (
        "capacity_reservation",
        "ebs_snapshot",
        "aurora_cluster",
        "aurora_instance",
    ):
        return service_for_resource_type(resource_type)
    return resource_type
