"""Vendor-neutral FOCUS v1.4 metadata for AWS resource types.

Single source of truth for the values the FOCUS renderer must emit that are
*not* derivable from AWS CUR vocabular: service identity, region display
names, the zonal/regional split, and the AWS-usage-type to FOCUS-Unit-Format
mapping.

Keeping these here rather than inside the observer or the expansion module
means the conformance tests can assert against the same tables the renderer
uses, and a new resource type only has to be registered once.

Decision D0 still applies: nothing in this module exposes CUR vocabulary
(``usage_type``, ``operation``) to callers. The unit map deliberately
*consumes* AWS CUR unit spellings and returns FOCUS spellings, so an
unmapped spelling fails loudly instead of leaking through.
"""

from __future__ import annotations

from dataclasses import dataclass

from curgen.zones import resolve_availability_zone


@dataclass(frozen=True)
class FocusServiceInfo:
    """Vendor-neutral service identity for one ``resource_type``.

    Attributes:
        name: Human-readable service name, e.g. ``"Amazon Elastic Compute Cloud"``.
        category: A FOCUS v1.4 ``ServiceCategory`` allowed value.
        subcategory: A FOCUS v1.4 ``ServiceSubcategory`` allowed value for
            ``category``.
    """

    name: str
    category: str
    subcategory: str


#: Resource type -> FOCUS service identity. Keyed by ``Resource.resource_type``
#: (not CUR's ``product_code``) so services that share a CUR product code still
#: resolve to distinct FOCUS identities -- NAT Gateway and EC2 both bill under
#: ``AmazonEC2`` but are different FOCUS services.
#:
#: Categories and subcategories follow the FOCUS v1.4 allowed values. Note that
#: FOCUS does not have a "Containers" *category*: EKS/ECS are Compute services
#: with the ``Containers`` subcategory.
FOCUS_SERVICE_INFO: dict[str, FocusServiceInfo] = {
    "ec2": FocusServiceInfo("Amazon Elastic Compute Cloud", "Compute", "Virtual Machines"),
    "elb": FocusServiceInfo(
        "Amazon Elastic Load Balancing", "Networking", "Application Networking"
    ),
    "ebs": FocusServiceInfo("Amazon Elastic Block Store", "Storage", "Block Storage"),
    "lambda": FocusServiceInfo("AWS Lambda", "Compute", "Serverless Compute"),
    "dynamodb": FocusServiceInfo("Amazon DynamoDB", "Databases", "NoSQL Databases"),
    "eks_cluster": FocusServiceInfo("Amazon Elastic Kubernetes Service", "Compute", "Containers"),
    "eks_nodegroup": FocusServiceInfo("Amazon Elastic Kubernetes Service", "Compute", "Containers"),
    "ecs_service": FocusServiceInfo("Amazon Elastic Container Service", "Compute", "Containers"),
    "ecs_task": FocusServiceInfo("Amazon Elastic Container Service", "Compute", "Containers"),
    "elasticache": FocusServiceInfo("Amazon ElastiCache", "Databases", "Caching"),
    "redshift": FocusServiceInfo("Amazon Redshift", "Databases", "Data Warehouses"),
    "opensearch": FocusServiceInfo("Amazon OpenSearch Service", "Analytics", "Search"),
    "rds": FocusServiceInfo(
        "Amazon Relational Database Service", "Databases", "Relational Databases"
    ),
    "s3": FocusServiceInfo("Amazon Simple Storage Service", "Storage", "Object Storage"),
    "sqs": FocusServiceInfo("Amazon Simple Queue Service", "Integration", "Messaging"),
    "sns": FocusServiceInfo("Amazon Simple Notification Service", "Integration", "Messaging"),
    "natgateway": FocusServiceInfo(
        "Amazon Virtual Private Cloud", "Networking", "Network Connectivity"
    ),
    "cloudfront": FocusServiceInfo("Amazon CloudFront", "Networking", "Content Delivery"),
    "cloudwatchlogs": FocusServiceInfo(
        "Amazon CloudWatch", "Management and Governance", "Observability"
    ),
    # KMS decision: FOCUS has no key-management subcategory, so KMS maps to
    # Security / Secret Management alongside Secrets Manager. The alternative,
    # "Other (Security)", would erase the fact that KMS is key material at
    # rest; "Secret Management" is the closest semantic match.
    "kms": FocusServiceInfo("AWS Key Management Service", "Security", "Secret Management"),
    "apigateway": FocusServiceInfo("Amazon API Gateway", "Integration", "API Management"),
    "secretsmanager": FocusServiceInfo("AWS Secrets Manager", "Security", "Secret Management"),
    "bedrock": FocusServiceInfo("Amazon Bedrock", "AI and Machine Learning", "AI Platforms"),
}

#: Identity for resource types the taxonomy does not know yet. The subcategory
#: must be the allowed ``Other (Other)`` spelling, not bare ``"Other"``.
_FOCUS_DEFAULT_SERVICE_INFO = FocusServiceInfo("AWS", "Other", "Other (Other)")


def focus_service_info(resource_type: str) -> FocusServiceInfo:
    """Resolve a resource type to its FOCUS service identity.

    Args:
        resource_type: A ``Resource.resource_type`` value. Matching is
            case-insensitive and treats ``-`` as ``_``.

    Returns:
        The registered identity, or the ``Other``/``Other (Other)`` fallback
        for an unknown type. The fallback is a valid FOCUS identity rather
        than an error so new resource types render conformantly before their
        taxonomy entry lands.
    """
    key = resource_type.lower().replace("-", "_")
    return FOCUS_SERVICE_INFO.get(key, _FOCUS_DEFAULT_SERVICE_INFO)


#: AWS region code -> AWS human-readable name, for the 36 standard regions in
#: ``pricing/aws_pricing.json``. Values come from the AWS Regions table
#: (https://docs.aws.amazon.com/general/latest/gr/rande.html). Local Zones,
#: Wavelength Zones, Outposts and the China partition are not modelled.
REGION_DISPLAY_NAMES: dict[str, str] = {
    "af-south-1": "Africa (Cape Town)",
    "ap-east-1": "Asia Pacific (Hong Kong)",
    "ap-east-2": "Asia Pacific (Taipei)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)",
    "ap-northeast-3": "Asia Pacific (Osaka)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-south-2": "Asia Pacific (Hyderabad)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-southeast-3": "Asia Pacific (Jakarta)",
    "ap-southeast-4": "Asia Pacific (Melbourne)",
    "ap-southeast-5": "Asia Pacific (Malaysia)",
    "ap-southeast-6": "Asia Pacific (New Zealand)",
    "ap-southeast-7": "Asia Pacific (Thailand)",
    "ca-central-1": "Canada (Central)",
    "ca-west-1": "Canada West (Calgary)",
    "eu-central-1": "Europe (Frankfurt)",
    "eu-central-2": "Europe (Zurich)",
    "eu-north-1": "Europe (Stockholm)",
    "eu-south-1": "Europe (Milan)",
    "eu-south-2": "Europe (Spain)",
    "eu-west-1": "Europe (Ireland)",
    "eu-west-2": "Europe (London)",
    "eu-west-3": "Europe (Paris)",
    "il-central-1": "Israel (Tel Aviv)",
    "me-central-1": "Middle East (UAE)",
    "me-south-1": "Middle East (Bahrain)",
    "mx-central-1": "Mexico (Central)",
    "sa-east-1": "South America (São Paulo)",
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-gov-east-1": "AWS GovCloud (US-East)",
    "us-gov-west-1": "AWS GovCloud (US-West)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
}


def focus_region_name(region: str) -> str:
    """Return the human-readable AWS name for a region code.

    FOCUS requires ``RegionName`` to be populated and to differ from
    ``RegionId``. An unrecognised code therefore gets a readable fallback
    including the code, never the bare code itself.

    Args:
        region: An AWS region code, e.g. ``"us-east-1"``.

    Returns:
        The display name, or ``"<region> (unknown display name)"``.
    """
    return REGION_DISPLAY_NAMES.get(region, f"{region} (unknown display name)")


#: Resource types that FOCUS treats as zonal. Everything else is regional or
#: global and must leave ``AvailabilityZone`` null.
ZONAL_RESOURCE_TYPES: frozenset[str] = frozenset(
    {"ec2", "ebs", "rds", "elasticache", "opensearch", "redshift", "natgateway"}
)


def focus_availability_zone(
    resource_type: str, region: str, resource_id: str, pinned: str | None = None
) -> str | None:
    """Return the FOCUS ``AvailabilityZone`` for a resource, if zonal.

    The simulator derives a per-resource zone from the resource ID (so a
    region's resources spread across its real zones), unless the scenario pins
    the resource's zone. Both cases resolve through
    :func:`curgen.zones.resolve_availability_zone`, the shared oracle, so
    FOCUS, CUR 2.0, ground truth and commitment allocation agree on a
    resource's zone -- which is what lets a zonal Reservation match the same
    usage in every renderer.

    Args:
        resource_type: A ``Resource.resource_type`` value. Only zonal types
            carry a zone; regional and global types get ``None``.
        region: The resource's AWS region code. An empty region has no zone.
        resource_id: The resource's ID; selects the seed-derived zone when no
            zone is pinned.
        pinned: The scenario-pinned zone for this resource, or ``None`` to
            derive the zone from ``resource_id``.

    Returns:
        The resolved zone for a zonal resource type, else ``None`` (FOCUS leaves
        ``AvailabilityZone`` null for regional and global services).
    """
    key = resource_type.lower().replace("-", "_")
    if key in ZONAL_RESOURCE_TYPES:
        return resolve_availability_zone(resource_id, region, pinned)
    return None


#: AWS CUR usage-type unit spelling -> FOCUS v1.4 Unit Format. Every
#: ``unit=`` spelling in ``src/curgen/pricing.py`` must appear here.
FOCUS_UNIT_MAP: dict[str, str] = {
    "GB": "GB",
    "GB-Hours": "GB-Hours",
    "GB-Hrs": "GB-Hours",
    "GB-Mo": "GB-Months",
    "GB-Second": "GB-Seconds",
    "Hrs": "Hours",
    "IOPS-Mo": "IOPS-Months",
    "LCU-Hrs": "LCU-Hours",
    "MBps-Mo": "MBps-Months",
    "Minutes": "Minutes",
    "ReadCapacityUnit-Hrs": "ReadCapacityUnit-Hours",
    "ReadRequestUnits": "ReadRequestUnits",
    "Requests": "Requests",
    "Tokens": "Tokens",
    "WriteCapacityUnit-Hrs": "WriteCapacityUnit-Hours",
    "WriteRequestUnits": "WriteRequestUnits",
    "vCPU-Hours": "vCPU-Hours",
}


def focus_unit(unit: str) -> str:
    """Translate an AWS CUR unit spelling into FOCUS v1.4 Unit Format.

    DELIBERATELY raises :class:`KeyError` for an unmapped spelling rather than
    passing the input through. AWS CUR spellings such as ``"Hrs"`` or
    ``"GB-Mo"`` are not valid FOCUS units, and silently emitting them would
    produce conformant-looking output that fails validation. A loud failure at
    the point a new unit is introduced is cheaper than a downstream validator
    error on a whole run.

    Args:
        unit: An AWS CUR ``unit`` value, e.g. ``"Hrs"``.

    Returns:
        The FOCUS spelling, e.g. ``"Hours"``.

    Raises:
        KeyError: If ``unit`` has no registered FOCUS spelling.
    """
    return FOCUS_UNIT_MAP[unit]
