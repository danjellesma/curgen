"""Vendor-neutral FOCUS v1.4 metadata for AWS product codes.

Single source of truth for the values the FOCUS renderer must emit that are
*not* derivable from AWS CUR vocabular: service identity, region display
names, the zonal/regional split, and the AWS-usage-type to FOCUS-Unit-Format
mapping.

Service identity is keyed by the AWS product code (``AmazonEC2``, ``AWSELB``,
...) that CUR 2.0 emits as ``line_item_product_code``, mirroring how AWS's own
FOCUS export names services: everything billed under one product code carries
one FOCUS service identity. Keeping these here rather than inside the observer
or the expansion module means the conformance tests can assert against the
same tables the renderer uses, and a new product code only has to be
registered once.

Decision D0 still applies: nothing in this module exposes CUR vocabulary
(``usage_type``, ``operation``) to callers. The unit map deliberately
*consumes* AWS CUR unit spellings and returns FOCUS spellings, so an
unmapped spelling fails loudly instead of leaking through.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from curgen.zones import resolve_availability_zone


@dataclass(frozen=True)
class FocusServiceInfo:
    """Vendor-neutral service identity for one AWS product code.

    Attributes:
        name: Human-readable service name, e.g. ``"Amazon Elastic Compute Cloud"``.
        category: A FOCUS v1.4 ``ServiceCategory`` allowed value.
        subcategory: A FOCUS v1.4 ``ServiceSubcategory`` allowed value for
            ``category``.
    """

    name: str
    category: str
    subcategory: str


#: AWS product code -> FOCUS service identity. Keyed by the value CUR 2.0 emits
#: as ``line_item_product_code`` (see
#: :func:`curgen.expansion.get_interval_cur_metadata`), because AWS's own FOCUS
#: export names a service after the product it bills under. That means EBS
#: volumes, NAT Gateways and EKS node groups -- all billed under ``AmazonEC2`` --
#: carry ``Amazon Elastic Compute Cloud``/``Compute``/``Virtual Machines``, and
#: a resource type never gets a service identity of its own.
#:
#: Categories and subcategories follow the FOCUS v1.4 allowed values. Note that
#: FOCUS does not have a "Containers" *category*: EKS control-plane and ECS
#: usage are Compute services with the ``Containers`` subcategory.
FOCUS_SERVICE_INFO: dict[str, FocusServiceInfo] = {
    "AmazonEC2": FocusServiceInfo("Amazon Elastic Compute Cloud", "Compute", "Virtual Machines"),
    "AWSELB": FocusServiceInfo(
        "Amazon Elastic Load Balancing", "Networking", "Application Networking"
    ),
    "AWSLambda": FocusServiceInfo("AWS Lambda", "Compute", "Serverless Compute"),
    "AmazonDynamoDB": FocusServiceInfo("Amazon DynamoDB", "Databases", "NoSQL Databases"),
    "AmazonEKS": FocusServiceInfo("Amazon Elastic Kubernetes Service", "Compute", "Containers"),
    "AmazonECS": FocusServiceInfo("Amazon Elastic Container Service", "Compute", "Containers"),
    "AmazonElastiCache": FocusServiceInfo("Amazon ElastiCache", "Databases", "Caching"),
    "AmazonRedshift": FocusServiceInfo("Amazon Redshift", "Databases", "Data Warehouses"),
    "AmazonES": FocusServiceInfo("Amazon OpenSearch Service", "Analytics", "Search"),
    "AmazonRDS": FocusServiceInfo(
        "Amazon Relational Database Service", "Databases", "Relational Databases"
    ),
    "AmazonS3": FocusServiceInfo("Amazon Simple Storage Service", "Storage", "Object Storage"),
    "AWSQueueService": FocusServiceInfo("Amazon Simple Queue Service", "Integration", "Messaging"),
    "AmazonSNS": FocusServiceInfo("Amazon Simple Notification Service", "Integration", "Messaging"),
    "AmazonCloudFront": FocusServiceInfo("Amazon CloudFront", "Networking", "Content Delivery"),
    "AmazonCloudWatch": FocusServiceInfo(
        "Amazon CloudWatch", "Management and Governance", "Observability"
    ),
    # KMS decision: FOCUS has no key-management subcategory, so KMS maps to
    # Security / Secret Management alongside Secrets Manager. The alternative,
    # "Other (Security)", would erase the fact that KMS is key material at
    # rest; "Secret Management" is the closest semantic match.
    "awskms": FocusServiceInfo("AWS Key Management Service", "Security", "Secret Management"),
    "AmazonApiGateway": FocusServiceInfo("Amazon API Gateway", "Integration", "API Management"),
    "AWSSecretsManager": FocusServiceInfo("AWS Secrets Manager", "Security", "Secret Management"),
    "AmazonBedrock": FocusServiceInfo("Amazon Bedrock", "AI and Machine Learning", "Generative AI"),
    "AmazonSageMaker": FocusServiceInfo(
        "Amazon SageMaker", "AI and Machine Learning", "Machine Learning"
    ),
    "AmazonAthena": FocusServiceInfo("Amazon Athena", "Analytics", "Data Processing"),
    "AWSGlue": FocusServiceInfo("AWS Glue", "Analytics", "Data Processing"),
    "AmazonVPC": FocusServiceInfo(
        "Amazon Virtual Private Cloud", "Networking", "Network Infrastructure"
    ),
    "AWSSupportDeveloper": FocusServiceInfo(
        "AWS Support (Developer)", "Management and Governance", "Support"
    ),
    "AWSSupportBusiness": FocusServiceInfo(
        "AWS Support (Business)", "Management and Governance", "Support"
    ),
    "AWSSupportEnterprise": FocusServiceInfo(
        "AWS Support (Enterprise)", "Management and Governance", "Support"
    ),
}

#: Lower-cased view of :data:`FOCUS_SERVICE_INFO` for the lookup below. Derived,
#: not a second table: every entry comes from the mapping above.
_FOCUS_SERVICE_INFO_BY_LOWER: dict[str, FocusServiceInfo] = {
    product_code.lower(): info for product_code, info in FOCUS_SERVICE_INFO.items()
}

#: Identity for product codes the taxonomy does not know yet. The subcategory
#: must be the allowed ``Other (Other)`` spelling, not bare ``"Other"``.
_FOCUS_DEFAULT_SERVICE_INFO = FocusServiceInfo("AWS", "Other", "Other (Other)")


def focus_service_info(product_code: str) -> FocusServiceInfo:
    """Resolve an AWS product code to its FOCUS service identity.

    Args:
        product_code: The ``line_item_product_code`` CUR 2.0 emits for the
            usage, e.g. ``"AmazonEC2"``. Matching is case-insensitive.

    Returns:
        The registered identity, or the ``Other``/``Other (Other)`` fallback
        for an unknown code. The fallback is a valid FOCUS identity rather
        than an error so a new product code renders conformantly before its
        taxonomy entry lands.
    """
    return _FOCUS_SERVICE_INFO_BY_LOWER.get(
        product_code.strip().lower(), _FOCUS_DEFAULT_SERVICE_INFO
    )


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


#: The region code and name AWS writes on a Savings Plan recurring fee, which
#: belongs to no region.
SAVINGS_PLAN_GLOBAL_REGION: Final = "global"
SAVINGS_PLAN_GLOBAL_LOCATION: Final = "Any"


def focus_region_name(region: str) -> str:
    """Return the human-readable AWS name for a region code.

    FOCUS requires ``RegionName`` to be populated and to differ from
    ``RegionId``. An unrecognised code therefore gets a readable fallback
    including the code, never the bare code itself.

    Args:
        region: An AWS region code, e.g. ``"us-east-1"``, or
            :data:`SAVINGS_PLAN_GLOBAL_REGION`.

    Returns:
        The display name, or ``"<region> (unknown display name)"``.
    """
    if region == SAVINGS_PLAN_GLOBAL_REGION:
        return SAVINGS_PLAN_GLOBAL_LOCATION
    return REGION_DISPLAY_NAMES.get(region, f"{region} (unknown display name)")


#: Resource types that FOCUS treats as zonal. Everything else is regional or
#: global and must leave ``AvailabilityZone`` null.
ZONAL_RESOURCE_TYPES: frozenset[str] = frozenset(
    {
        "ec2",
        "capacity_reservation",
        "ebs",
        "rds",
        "aurora_instance",
        "elasticache",
        "opensearch",
        "redshift",
        "natgateway",
        "data_transfer",
    }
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
    "ACU-Hr": "ACU-Hours",
    "API Requests": "Requests",
    "Alarms": "Alarms",
    "Dashboards": "Dashboards",
    "DPU-Hour": "DPU-Hours",
    "GB": "GB",
    "GigaBytes": "GB",
    "GB-Hours": "GB-Hours",
    "GB-Hrs": "GB-Hours",
    "GB-Mo": "GB-Months",
    "GB-Second": "GB-Seconds",
    "Hrs": "Hours",
    "Hours": "Hours",
    "hour": "Hours",
    "IOPS-Mo": "IOPS-Months",
    "IOs": "IOs",
    "Keys": "Keys",
    "Lambda-GB-Second": "GB-Seconds",
    "LCU-Hrs": "LCU-Hours",
    "Metrics": "Metrics",
    "GiBps-mo": "GiBps-Months",
    "Minutes": "Minutes",
    "Months": "Months",
    "Obj-Month": "Object-Months",
    "Objects": "Objects",
    "ReadCapacityUnit-Hrs": "ReadCapacityUnit-Hours",
    "ReadRequestUnits": "ReadRequestUnits",
    "Request": "Requests",
    "Requests": "Requests",
    "Secrets": "Secrets",
    "Terabytes": "TB",
    "Tokens": "Tokens",
    "WriteCapacityUnit-Hrs": "WriteCapacityUnit-Hours",
    "WriteRequestUnits": "WriteRequestUnits",
    "hours": "Hours",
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
