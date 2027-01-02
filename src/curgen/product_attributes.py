"""AWS CUR 2.0 product columns and ``product`` map values.

This module is a pure lookup layer: given the identity of a line item
(product code, usage type, operation, region) and the descriptive fields the
interval ledger already carries, it returns the values AWS writes into the
CUR 2.0 ``product_*`` columns and into the ``product`` map.

The map holds legacy CUR 1.0 product attributes whose names have no top-level
CUR 2.0 column, with the legacy ``product_`` prefix removed (snake_case).
Attributes that do have a top-level column (``instance_type``,
``instance_family``, ``location``, ``operation``, ``usagetype``,
``pricing_unit``, ``servicecode``, ``sku``, ...) are deliberately absent from
the map. Empty values are omitted and entries are sorted by key.

Instance-type facts are derived from a compact family table (processor,
current-generation flag, instance-family wording, plus uniform family memory
per standard size unit and uniform optional attributes) with a short list of
documented exceptions for the few families whose values vary by size. CPU and
memory are derived only for sizes where that derivation matches AWS's
published facts; anything not safely derivable is omitted rather than
guessed. Unknown families and unknown usage kinds simply yield fewer keys.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, NamedTuple

from curgen.edge_geography import CLOUDFRONT_PRODUCT_CODE, EDGE_LOCATION_TYPE, edge_geography
from curgen.focus_metadata import (
    REGION_DISPLAY_NAMES,
    SAVINGS_PLAN_GLOBAL_LOCATION,
    SAVINGS_PLAN_GLOBAL_REGION,
)
from curgen.usage_types import RESERVATION_USAGE, UNUSED_RESERVATION_USAGE


class TransferEndpoints(NamedTuple):
    """The two ends of a data-transfer row, in ``product_from_*`` / ``product_to_*`` terms.

    A region code is ``None`` where AWS publishes none: an edge geography is not
    a region, and neither is a destination outside AWS.
    """

    from_location: str
    from_location_type: str
    from_region_code: str | None
    to_location: str
    to_location_type: str
    to_region_code: str | None


@dataclass(frozen=True, slots=True)
class ProductAttributes:
    """Resolved CUR 2.0 product columns and product-map entries.

    Attributes:
        product_family: Value for ``product_product_family``, or ``None``
            when AWS populates no family for the usage kind.
        servicecode: Value for ``product_servicecode`` (``AWSDataTransfer``
            for data-transfer rows billed under EC2/S3, otherwise the product
            code).
        location: AWS price-list display name for the region, or for CloudFront's
            edge geography. ``None`` for data-transfer rows (AWS carries their
            endpoints in from/to).
        location_type: ``"AWS Region"`` or ``"AWS Edge Location"``, or ``None``
            when the row has no location.
        instance_family: AWS instance-family wording (``"General purpose"``,
            ``"Memory optimized"``, ...), or ``None`` when the row has no
            instance family.
        attributes: Sorted ``(key, value)`` entries for the ``product`` map.
        internet_egress: Where an internet data transfer row starts and ends, or
            ``None`` for every other row. Transfer between zones or regions is
            not resolved here: the usage type does not name both ends, so the
            renderer carries them from the declared flow.
        fee_code: Value for ``product_fee_code``, which AWS sets on a few S3 meters.
        fee_description: Value for ``product_fee_description``, set with ``fee_code``.
    """

    product_family: str | None
    servicecode: str
    location: str | None
    location_type: str | None
    instance_family: str | None
    attributes: tuple[tuple[str, str], ...]
    internet_egress: TransferEndpoints | None = None
    fee_code: str | None = None
    fee_description: str | None = None


class _FamilyFacts(NamedTuple):
    """Compact per-family instance facts shared by the instance kinds."""

    processor: str
    generation: str
    family: str
    memory_per_unit: str
    features: str = ""
    storage: str = ""


#: ``GPU`` attribute from AWS's EC2 price list, by family and size. AWS also counts
#: Inferentia, Trainium and other accelerator chips here, and lists fractions for shared
#: GPUs. A type AWS publishes no count for is absent, so its row carries no ``gpu`` key.
_EC2_GPU_COUNTS: Final[dict[str, dict[str, str]]] = {
    "dl2q": {"24xlarge": "8"},
    "g2": {"2xlarge": "1", "8xlarge": "4"},
    "g3": {"16xlarge": "4", "4xlarge": "1", "8xlarge": "2"},
    "g3s": {"xlarge": "1"},
    "g4ad": {"16xlarge": "4", "2xlarge": "1", "4xlarge": "1", "8xlarge": "2", "xlarge": "1"},
    "g4dn": {
        "12xlarge": "4",
        "16xlarge": "1",
        "2xlarge": "1",
        "4xlarge": "1",
        "8xlarge": "1",
        "metal": "8",
        "xlarge": "1",
    },
    "g5": {
        "12xlarge": "4",
        "16xlarge": "1",
        "24xlarge": "4",
        "2xlarge": "1",
        "48xlarge": "8",
        "4xlarge": "1",
        "8xlarge": "1",
        "xlarge": "1",
    },
    "g5g": {
        "16xlarge": "2",
        "2xlarge": "1",
        "4xlarge": "1",
        "8xlarge": "1",
        "metal": "2",
        "xlarge": "1",
    },
    "g6": {
        "12xlarge": "4",
        "16xlarge": "1",
        "24xlarge": "4",
        "2xlarge": "1",
        "48xlarge": "8",
        "4xlarge": "1",
        "8xlarge": "1",
        "xlarge": "1",
    },
    "g6e": {
        "12xlarge": "4",
        "16xlarge": "1",
        "24xlarge": "4",
        "2xlarge": "1",
        "48xlarge": "8",
        "4xlarge": "1",
        "8xlarge": "1",
        "xlarge": "1",
    },
    "g6f": {"2xlarge": "0.25", "4xlarge": "0.5", "large": "0.125", "xlarge": "0.125"},
    "g7": {
        "12xlarge": "2",
        "24xlarge": "4",
        "2xlarge": "1",
        "48xlarge": "8",
        "4xlarge": "1",
        "8xlarge": "1",
        "metal": "8",
    },
    "g7e": {
        "12xlarge": "2",
        "24xlarge": "4",
        "2xlarge": "1",
        "48xlarge": "8",
        "4xlarge": "1",
        "8xlarge": "1",
    },
    "gr6": {"4xlarge": "1", "8xlarge": "1"},
    "gr6f": {"4xlarge": "0.5"},
    "inf1": {"24xlarge": "16", "2xlarge": "1", "6xlarge": "4", "xlarge": "1"},
    "inf2": {"24xlarge": "6", "48xlarge": "12", "8xlarge": "1", "xlarge": "1"},
    "p2": {"16xlarge": "16", "8xlarge": "8", "xlarge": "1"},
    "p3": {"16xlarge": "8", "2xlarge": "1", "8xlarge": "4"},
    "p3dn": {"24xlarge": "8"},
    "p4d": {"24xlarge": "8"},
    "p4de": {"24xlarge": "8"},
    "p5": {"48xlarge": "8", "4xlarge": "1"},
    "p5e": {"48xlarge": "8"},
    "p5en": {"48xlarge": "8"},
    "p6-b200": {"48xlarge": "8"},
    "p6-b300": {"48xlarge": "8"},
    "trn1": {"2xlarge": "1", "32xlarge": "16"},
    "trn1n": {"32xlarge": "16"},
}


#: Legacy CUR 1.0 product attribute names (minus ``product_``) allowed in the
#: CUR 2.0 ``product`` map. Kept as a guard so the renderer can never leak an
#: attribute that already has its own top-level column.
_ATTRIBUTE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "alarm_type",
        "availability",
        "capacitystatus",
        "cache_engine",
        "current_generation",
        "database_edition",
        "database_engine",
        "deployment_option",
        "durability",
        "engine_code",
        "gpu",
        "group",
        "group_description",
        "instance_type_family",
        "license_model",
        "marketoption",
        "memory",
        "network_performance",
        "operating_system",
        "physical_processor",
        "pre_installed_sw",
        "processor_architecture",
        "processor_features",
        "product_name",
        "region",
        "servicename",
        "storage",
        "storage_class",
        "storage_media",
        "tenancy",
        "transfer_type",
        "vcpu",
        "volume_api_name",
        "volume_type",
    }
)

#: Standard EC2/RDS size units relative to ``large`` (``large == 2``).
_SIZE_FACTORS: Final[dict[str, Decimal]] = {
    "nano": Decimal("0.125"),
    "micro": Decimal("0.25"),
    "small": Decimal("0.5"),
    "medium": Decimal("1"),
    "large": Decimal("2"),
    "xlarge": Decimal("4"),
    "2xlarge": Decimal("8"),
    "3xlarge": Decimal("12"),
    "4xlarge": Decimal("16"),
    "6xlarge": Decimal("24"),
    "8xlarge": Decimal("32"),
    "9xlarge": Decimal("36"),
    "10xlarge": Decimal("40"),
    "12xlarge": Decimal("48"),
    "16xlarge": Decimal("64"),
    "18xlarge": Decimal("72"),
    "24xlarge": Decimal("96"),
    "32xlarge": Decimal("128"),
    "48xlarge": Decimal("192"),
    "56xlarge": Decimal("224"),
    "64xlarge": Decimal("256"),
    "96xlarge": Decimal("384"),
    "112xlarge": Decimal("448"),
    "224xlarge": Decimal("896"),
}

#: Region display-name spellings AWS's price list uses where they differ from
#: the FOCUS vocabulary in :data:`curgen.focus_metadata.REGION_DISPLAY_NAMES`.
_PRICE_LIST_LOCATION_OVERRIDES: Final[dict[str, str]] = {
    "eu-central-1": "EU (Frankfurt)",
    "eu-north-1": "EU (Stockholm)",
    "eu-south-1": "EU (Milan)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)",
    "sa-east-1": "South America (Sao Paulo)",
}

#: AWS's name and type for a destination on the internet.
_INTERNET_LOCATION: Final = "External"
_INTERNET_LOCATION_TYPE: Final = "Other"

#: Short usage-type prefixes AWS uses for regions and CloudFront geographies.
#: Listed rather than matched by a loose regex so product prefixes such as
#: ``IA-`` (DynamoDB) or ``PL-`` (SNS) are never mistaken for regions.
_USAGE_SHORT_PREFIXES: Final[frozenset[str]] = frozenset(
    {
        "AFS1",
        "APE1",
        "APE2",
        "APN1",
        "APN2",
        "APN3",
        "APS1",
        "APS2",
        "APS3",
        "APS4",
        "APS5",
        "APS6",
        "APS7",
        "APS8",
        "APS9",
        "AU",
        "CA",
        "CAN1",
        "CAN2",
        "EU",
        "EUC1",
        "EUC2",
        "EUN1",
        "EUS1",
        "EUS2",
        "EUW2",
        "EUW3",
        "Global",
        "ILC1",
        "IN",
        "JP",
        "ME",
        "MEC1",
        "MES1",
        "MXC1",
        "SA",
        "SAE1",
        "UGE1",
        "UGW1",
        "US",
        "USE1",
        "USE2",
        "USW1",
        "USW2",
        "ZA",
        "AP",
    }
)

_FULL_USAGE_PREFIX: Final[re.Pattern[str]] = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-\d+-")
_FULL_USAGE_PREFIX_ALT: Final[re.Pattern[str]] = re.compile(
    r"^(?:global|us|eu|ap|ca|sa|me|af)-[a-z]+-\d+-"
)

_SERVICE_NAMES: Final[dict[str, str]] = {
    "AmazonEC2": "Amazon Elastic Compute Cloud",
    "AWSELB": "Elastic Load Balancing",
    "AWSLambda": "AWS Lambda",
    "AmazonDynamoDB": "Amazon DynamoDB",
    "AmazonEKS": "Amazon Elastic Container Service for Kubernetes",
    "AmazonECS": "Amazon Elastic Container Service",
    "AmazonElastiCache": "Amazon ElastiCache",
    "AmazonRedshift": "Amazon Redshift",
    "AmazonES": "Amazon OpenSearch Service",
    "AmazonRDS": "Amazon Relational Database Service",
    "AmazonS3": "Amazon Simple Storage Service",
    "AWSQueueService": "Amazon Simple Queue Service",
    "AmazonSNS": "Amazon Simple Notification Service",
    "AmazonCloudFront": "Amazon CloudFront",
    "AmazonCloudWatch": "AmazonCloudWatch",
    "awskms": "AWS Key Management Service",
    "AmazonApiGateway": "Amazon API Gateway",
    "AWSSecretsManager": "AWS Secrets Manager",
    "AmazonBedrock": "Amazon Bedrock",
    "AmazonSageMaker": "Amazon SageMaker",
    "AmazonAthena": "Amazon Athena",
    "AWSGlue": "AWS Glue",
    "AmazonVPC": "Amazon Virtual Private Cloud",
    "AWSDataTransfer": "AWS Data Transfer",
    "ComputeSavingsPlans": "AWS Compute Savings Plans",
    "AWSSupportDeveloper": "AWS Support",
    "AWSSupportBusiness": "AWS Support",
    "AWSSupportEnterprise": "AWS Support",
}

#: AWS Glue usage types to AWS's product ``group``.
_GLUE_GROUPS: Final[dict[str, str]] = {
    "ETL-DPU-Hour": "ETL Job run",
    "ETL-Flex-DPU-Hour": "ETL Flex Job Run",
    "Crawler-DPU-Hour": "Data catalog crawler run",
    "Catalog-Storage": "Data catalog storage",
    "Catalog-Request": "Data catalog requests",
}

#: EC2 instance operation base (after stripping ``:SVnnn`` and ``:box``) to
#: (operating system, pre-installed software, license model).
_EC2_OPERATIONS: Final[dict[str, tuple[str, str, str]]] = {
    "RunInstances": ("Linux", "NA", "No License required"),
    "RunInstances:0002": ("Windows", "NA", "No License required"),
    "RunInstances:0004": ("Linux", "SQL Std", "No License required"),
    "RunInstances:0006": ("Windows", "SQL Std", "No License required"),
    "RunInstances:000g": ("SUSE", "NA", "No License required"),
    "RunInstances:0010": ("RHEL", "NA", "No License required"),
    "RunInstances:0014": ("RHEL", "SQL Std", "No License required"),
    "RunInstances:0100": ("Linux", "SQL Ent", "No License required"),
    "RunInstances:0102": ("Windows", "SQL Ent", "No License required"),
    "RunInstances:0110": ("RHEL", "SQL Ent", "No License required"),
    "RunInstances:0200": ("Linux", "SQL Web", "No License required"),
    "RunInstances:0202": ("Windows", "SQL Web", "No License required"),
    "RunInstances:0210": ("RHEL", "SQL Web", "No License required"),
    "RunInstances:0800": ("Windows", "NA", "Bring your own license"),
    "RunInstances:0g00": ("Ubuntu Pro", "NA", "No License required"),
    "RunInstances:1010": ("Red Hat Enterprise Linux with HA", "NA", "No License required"),
    "RunInstances:1014": ("Red Hat Enterprise Linux with HA", "SQL Std", "No License required"),
    "RunInstances:1110": ("Red Hat Enterprise Linux with HA", "SQL Ent", "No License required"),
}

#: Per-type EC2 processor exceptions within families whose processor varies
#: by size (c5, c5d, m4).
_EC2_PROCESSOR_OVERRIDES: Final[dict[str, str]] = {
    "c5.12xlarge": "Intel Xeon Platinum 8275L",
    "c5.24xlarge": "Intel Xeon Platinum 8275L",
    "c5.metal": "Intel Xeon Platinum 8275L",
    "c5d.12xlarge": "Intel Xeon Platinum 8275L",
    "c5d.24xlarge": "Intel Xeon Platinum 8275L",
    "c5d.metal": "Intel Xeon Platinum 8275L",
    "m4.16xlarge": "Intel Xeon E5-2686 v4 (Broadwell)",
}

#: EC2 operating systems that use EBS-backed storage in RDS too.
_EC2_FAMILY_RDS_STORAGE: Final[dict[str, str]] = {"EBS only": "EBS Only"}

#: RDS engine operation code to (database engine, database edition, license).
_RDS_ENGINES: Final[dict[int, tuple[str, str, str]]] = {
    2: ("MySQL", "", "No license required"),
    5: ("Oracle", "Enterprise", "Bring your own license"),
    10: ("SQL Server", "Express", "License included"),
    11: ("SQL Server", "Web", "License included"),
    12: ("SQL Server", "Standard", "License included"),
    14: ("PostgreSQL", "", "No license required"),
    15: ("SQL Server", "Enterprise", "License included"),
    16: ("Aurora MySQL", "", "No license required"),
    18: ("MariaDB", "", "No license required"),
    19: ("Oracle", "Standard Two", "Bring your own license"),
    20: ("Oracle", "Standard Two", "License included"),
    21: ("Aurora PostgreSQL", "", "No license required"),
    27: ("Db2", "Community", "Bring your own license"),
    28: ("Db2", "Standard", "Bring your own license"),
    29: ("Db2", "Advanced", "Bring your own license"),
}

#: Caller engine spelling (CURGen short name) to RDS engine operation code.
_RDS_ENGINE_ALIASES: Final[dict[str, int]] = {
    "mysql": 2,
    "postgres": 14,
    "postgresql": 14,
    "mariadb": 18,
    "aurora-mysql": 16,
    "aurora-postgresql": 21,
    "sqlserver-ex": 10,
    "sqlserver-web": 11,
    "sqlserver-se": 12,
    "sqlserver-ee": 15,
    "oracle-se2": 20,
    "oracle-se2-li": 20,
    "oracle-se2-byol": 19,
    "oracle-ee": 5,
    "db2-se": 28,
    "db2-ae": 29,
    "db2-community": 27,
}

#: RDS families whose published vCPU count does not follow the standard
#: size-factor formula; vCPU is omitted for these families rather than guessed.
_RDS_VCPU_OMIT_FAMILIES: Final[frozenset[str]] = frozenset(
    {"m1", "m2", "m7i", "m8a", "m8i", "m8id", "r7i", "r8a", "r8i", "r8id", "t1", "x2m"}
)

#: EBS volume type key to (CUR Volume Type, Storage Media, Volume API Name).
_EBS_VOLUME_INFO: Final[dict[str, tuple[str, str, str]]] = {
    "standard": ("Magnetic", "HDD-backed", "standard"),
    "gp2": ("General Purpose", "SSD-backed", "gp2"),
    "gp3": ("General Purpose", "SSD-backed", "gp3"),
    "io1": ("Provisioned IOPS", "SSD-backed", "io1"),
    "io2": ("Provisioned IOPS", "SSD-backed", "io2"),
    "st1": ("Throughput Optimized HDD", "HDD-backed", "st1"),
    "sc1": ("Cold HDD", "HDD-backed", "sc1"),
}

#: RDS storage type key to (CUR Volume Type, Storage Media, Volume Name).
_RDS_VOLUME_INFO: Final[dict[str, tuple[str, str, str]]] = {
    "gp2": ("General Purpose", "SSD", "gp2"),
    "gp3": ("General Purpose-GP3", "SSD", "gp3"),
    "io1": ("Provisioned IOPS", "SSD", "io1"),
    "io2": ("Provisioned IOPS-IO2", "SSD", "io2"),
}

_RDS_IOPS_DESCRIPTIONS: Final[dict[str, str]] = {
    "gp3": "RDS Provisioned GP3 IOPS",
    "io1": "RDS Provisioned IOPS",
    "io2": "RDS Provisioned IO2 IOPS",
}

#: S3 TimedStorage usage type to (Storage Class, Volume Type, Availability,
#: Durability) exactly as AWS's AmazonS3 offer publishes it.
_S3_STORAGE: Final[dict[str, tuple[str, str, str, str]]] = {
    "TimedStorage-ByteHrs": ("General Purpose", "Standard", "99.99%", "99.999999999%"),
    "TimedStorage-SIA-ByteHrs": (
        "Infrequent Access",
        "Standard - Infrequent Access",
        "99.9%",
        "99.999999999%",
    ),
    "TimedStorage-ZIA-ByteHrs": (
        "Infrequent Access",
        "One Zone - Infrequent Access",
        "99.5%",
        "99.999999999%",
    ),
    "TimedStorage-GlacierByteHrs": ("Archive", "Amazon Glacier", "N/A", "99.999999999%"),
    "TimedStorage-GDA-Staging": ("Archive", "Glacier Deep Archive", "99.99%", "99.999999999%"),
    "TimedStorage-GDA-ByteHrs": ("Archive", "Glacier Deep Archive", "99.99%", "99.999999999%"),
    "TimedStorage-GIR-ByteHrs": (
        "Archive Instant Retrieval",
        "Glacier Instant Retrieval",
        "99.9%",
        "99.999999999%",
    ),
    "TimedStorage-RRS-ByteHrs": ("Non-Critical Data", "Reduced Redundancy", "99.99%", "99.99%"),
    "TimedStorage-INT-FA-ByteHrs": (
        "Intelligent-Tiering",
        "Intelligent-Tiering Frequent Access",
        "N/A",
        "N/A",
    ),
    "TimedStorage-INT-IA-ByteHrs": (
        "Intelligent-Tiering",
        "Intelligent-Tiering Infrequent Access",
        "N/A",
        "N/A",
    ),
    "TimedStorage-INT-AIA-ByteHrs": (
        "Intelligent-Tiering",
        "Intelligent-Tiering Archive Instant Access",
        "N/A",
        "N/A",
    ),
    "TimedStorage-INT-AA-ByteHrs": (
        "Intelligent-Tiering",
        "IntelligentTieringArchiveAccess",
        "N/A",
        "N/A",
    ),
    "TimedStorage-INT-DAA-ByteHrs": (
        "Intelligent-Tiering",
        "IntelligentTieringDeepArchiveAccess",
        "N/A",
        "N/A",
    ),
    "TimedStorage-XZ-ByteHrs": (
        "High Performance",
        "Express One Zone",
        "99.9%",
        "99.999999999%",
    ),
}

#: S3 fee usage type to (product family, Fee Code, Fee Description) as AWS's AmazonS3 offer
#: publishes it. Most have no product family.
_S3_FEES: Final[dict[str, tuple[str | None, str, str]]] = {
    "EarlyDelete-SIA": (
        "Fee",
        "S3:EarlyDelete-SIA",
        "Pro-rated fee for objects deleted before 30 days in Standard-Infrequent Access volume",
    ),
    "EarlyDelete-ZIA": (
        "Fee",
        "S3:EarlyDelete-ZIA",
        "Pro-rated fee for objects deleted before 30 days in One Zone-Infrequent Access volume",
    ),
    "EarlyDelete-GIR": (
        None,
        "S3:EarlyDelete-GIR",
        "Pro-rated fee for objects deleted before 90 days in Glacier Instant Retrieval volume",
    ),
    "EarlyDelete-ByteHrs": (
        "Fee",
        "Glacier:EarlyDelete",
        "Pro-rated fee for deleting items prior to 90 days",
    ),
    "Standard-Retrieval-Bytes": (
        None,
        "S3-Standard-Retrieval",
        "Fee for Standard Retrieval of data stored",
    ),
    "Bulk-Retrieval-Bytes": (
        None,
        "S3-Bulk-Retrieval",
        "Fee for Bulk Retrieval of data stored",
    ),
    "Monitoring-Automation-INT": (
        None,
        "S3-Monitoring and Automation-ObjectCount",
        "Per object per month monitoring and automation fee for objects in Intelligent-Tiering",
    ),
}

_NO_FEE: Final[tuple[None, None, None]] = (None, None, None)

#: S3 retrieval usage type to (group, group description), in the API Request family.
_S3_RETRIEVALS: Final[dict[str, tuple[str, str]]] = {
    "Retrieval-SIA": (
        "S3-API-SIA-Retrieval",
        "Object Retrieval in Standard-Infrequent Access",
    ),
    "Retrieval-ZIA": (
        "S3-API-ZIA-Retrieval",
        "Object Retrieval in One Zone-Infrequent Access",
    ),
    "Retrieval-GIR": (
        "S3-API-GIR-Retrieval",
        "Object Retrieval in Glacier Instant Retrieval",
    ),
}

#: S3 lifecycle transition operation to the class named in its group description.
_S3_TRANSITION_TARGETS: Final[dict[str, str]] = {
    "S3-SIATransition": "Standard-Infrequent Access",
    "S3-ZIATransition": "One Zone-Infrequent Access",
    "S3-INTTransition": "Intelligent-Tiering",
    "S3-GIRTransition": "Glacier Instant Retrieval",
    "S3-GlacierTransition": "Glacier",
    "S3-GDATransition": "Glacier Deep Archive",
}

#: CURGen S3 storage-class names to the usagetype key in ``_S3_STORAGE``.
_S3_STORAGE_CLASS_CODES: Final[dict[str, str]] = {
    "STANDARD": "TimedStorage-ByteHrs",
    "STANDARD_IA": "TimedStorage-SIA-ByteHrs",
    "ONEZONE_IA": "TimedStorage-ZIA-ByteHrs",
    "GLACIER": "TimedStorage-GlacierByteHrs",
    "GLACIER_IR": "TimedStorage-GIR-ByteHrs",
    "DEEP_ARCHIVE": "TimedStorage-GDA-ByteHrs",
    "INTELLIGENT_TIERING": "TimedStorage-INT-FA-ByteHrs",
}

#: ElastiCache family to (current generation, instance family wording).
_CACHE_FAMILIES: Final[dict[str, tuple[str, str]]] = {
    "c7gn": ("Yes", "Network optimized"),
    "c8gn": ("Yes", "Network optimized"),
    "i8ge": ("Yes", "Storage optimized"),
    "m4": ("Yes", "Standard"),
    "m5": ("Yes", "Standard"),
    "m6g": ("Yes", "Standard"),
    "m7g": ("Yes", "Standard"),
    "m8g": ("Yes", "Standard"),
    "r4": ("Yes", "Memory optimized"),
    "r5": ("Yes", "Memory optimized"),
    "r6g": ("Yes", "Memory optimized"),
    "r6gd": ("Yes", "Memory optimized"),
    "r7g": ("Yes", "Memory optimized"),
    "r8g": ("Yes", "Memory optimized"),
    "t2": ("Yes", "Standard"),
    "t3": ("Yes", "Standard"),
    "t4g": ("Yes", "Standard"),
}

#: OpenSearch-only families not present in the EC2 instance table.
_ES_SPECIAL_FAMILIES: Final[dict[str, _FamilyFacts]] = {
    "oi2": _FamilyFacts("", "Yes", "OpenSearch Optimized", "8"),
    "om2": _FamilyFacts("", "Yes", "OpenSearch Optimized", "4"),
    "or1": _FamilyFacts("", "Yes", "OR1", "8"),
    "or2": _FamilyFacts("", "Yes", "OpenSearch Optimized", "8"),
    "ultrawarm1": _FamilyFacts("", "Yes", "ultrawarm.search", ""),
}

#: OpenSearch family current-generation overrides where its offer says Yes
#: while the EC2 offer still says No.
_ES_GENERATION_OVERRIDES: Final[dict[str, str]] = {"i2": "Yes", "m3": "Yes", "r3": "Yes"}

#: OpenSearch families whose memory is not derivable from the EC2 family unit.
_ES_MEMORY_OMIT_FAMILIES: Final[frozenset[str]] = frozenset({"r3"})

_REDSHIFT_FAMILIES: Final[frozenset[str]] = frozenset({"dc2", "ds2", "ra3", "rg"})
_REDSHIFT_RA3_VCPU: Final[dict[str, str]] = {
    "large": "2",
    "xlplus": "4",
    "4xlarge": "12",
    "16xlarge": "48",
}

#: RDS engine codes and operation prefixes.
_RDS_OPERATION_CODE = re.compile(r"^CreateDBInstance:(\d+)(?::box)?$")
_EC2_SPOT_SUFFIX = re.compile(r":SV\d{3}$")

_EC2_FAMILIES: Final[dict[str, _FamilyFacts]] = {
    "a1": _FamilyFacts("AWS Graviton Processor", "No", "General purpose", "2", "", "EBS only"),
    "c1": _FamilyFacts("Intel Xeon Family", "No", "Compute optimized", "", "", ""),
    "c3": _FamilyFacts(
        "Intel Xeon E5-2680 v2 (Ivy Bridge)",
        "No",
        "Compute optimized",
        "1.875",
        "Intel AVX; Intel Turbo",
        "",
    ),
    "c4": _FamilyFacts(
        "Intel Xeon E5-2666 v3 (Haswell)",
        "Yes",
        "Compute optimized",
        "1.875",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "c5": _FamilyFacts(
        "Intel Xeon Platinum 8124M", "Yes", "Compute optimized", "2", "", "EBS only"
    ),
    "c5a": _FamilyFacts(
        "AMD EPYC 7R32", "Yes", "Compute optimized", "2", "AMD Turbo; AVX; AVX2", "EBS only"
    ),
    "c5ad": _FamilyFacts(
        "AMD EPYC 7R32", "Yes", "Compute optimized", "2", "AMD Turbo; AVX; AVX2", ""
    ),
    "c5d": _FamilyFacts("Intel Xeon Platinum 8124M", "Yes", "Compute optimized", "2", "", ""),
    "c5n": _FamilyFacts(
        "Intel Xeon Platinum 8124M",
        "Yes",
        "Compute optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "c6a": _FamilyFacts(
        "AMD EPYC 7R13 Processor",
        "Yes",
        "Compute optimized",
        "2",
        "AMD Turbo; AVX; AVX2",
        "EBS only",
    ),
    "c6g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Compute optimized", "2", "", "EBS only"),
    "c6gd": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Compute optimized", "2", "", ""),
    "c6gn": _FamilyFacts(
        "AWS Graviton2 Processor", "Yes", "Compute optimized", "2", "", "EBS only"
    ),
    "c6i": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "c6id": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "c6in": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "c7a": _FamilyFacts(
        "AMD EPYC 9R14 Processor",
        "Yes",
        "Compute optimized",
        "2",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "c7g": _FamilyFacts("AWS Graviton3 Processor", "Yes", "Compute optimized", "2", "", "EBS only"),
    "c7gd": _FamilyFacts("AWS Graviton3 Processor", "Yes", "Compute optimized", "2", "", ""),
    "c7gn": _FamilyFacts(
        "AWS Graviton3 Processor", "Yes", "Compute optimized", "2", "", "EBS only"
    ),
    "c7i": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c7i-flex": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "c8a": _FamilyFacts(
        "AMD EPYC 9R45 Processor",
        "Yes",
        "Compute optimized",
        "2",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "c8g": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Compute optimized", "2", "", "EBS only"),
    "c8gb": _FamilyFacts(
        "AWS Graviton4 Processor", "Yes", "Compute optimized", "2", "", "EBS only"
    ),
    "c8gd": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Compute optimized", "2", "", ""),
    "c8gn": _FamilyFacts(
        "AWS Graviton4 Processor", "Yes", "Compute optimized", "2", "", "EBS only"
    ),
    "c8i": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c8i-flex": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c8ib": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c8id": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "c8in": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c8ine": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Compute optimized",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "c9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Compute optimized", "2", "", "EBS only"),
    "c9gd": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Compute optimized", "2", "", ""),
    "cr1": _FamilyFacts("Intel Xeon E5-2670", "No", "Memory optimized", "7.625", "", "2 x 120 SSD"),
    "d2": _FamilyFacts(
        "Intel Xeon E5-2676 v3 (Haswell)",
        "No",
        "Storage optimized",
        "7.625",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "",
    ),
    "d3": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)",
        "Yes",
        "Storage optimized",
        "8",
        "AVX; AVX2; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "d3en": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)",
        "Yes",
        "Storage optimized",
        "4",
        "AVX; AVX2; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "dl1": _FamilyFacts(
        "Intel Xeon Platinum 8275L",
        "Yes",
        "Machine Learning ASIC Instances",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "4 x 1000 GB NVMe SSD",
    ),
    "f1": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "FPGA Instances",
        "15.25",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "",
    ),
    "f2": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "FPGA Instances", "", "AMD Turbo; AVX; AVX2", ""
    ),
    "g2": _FamilyFacts(
        "Intel Xeon E5-2670 (Sandy Bridge)",
        "No",
        "GPU instance",
        "1.875",
        "Intel AVX; Intel Turbo",
        "",
    ),
    "g3": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "GPU instance",
        "7.625",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "g3s": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)", "Yes", "GPU instance", "7.625", "", "EBS only"
    ),
    "g4ad": _FamilyFacts("AMD EPYC 7R32", "Yes", "GPU instance", "4", "AMD Turbo; AVX; AVX2", ""),
    "g4dn": _FamilyFacts(
        "Intel Xeon Family",
        "Yes",
        "GPU instance",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "g5": _FamilyFacts("AMD EPYC 7R32", "Yes", "GPU instance", "4", "AMD Turbo; AVX; AVX2", ""),
    "g5g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "GPU instance", "2", "", "EBS only"),
    "g6": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "GPU instance", "4", "AMD Turbo; AVX; AVX2", ""
    ),
    "g6e": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "GPU instance", "8", "AMD Turbo; AVX; AVX2", ""
    ),
    "g6f": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "GPU instance", "4", "AMD Turbo; AVX; AVX2", ""
    ),
    "g7": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "GPU instance",
        "4",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "g7e": _FamilyFacts(
        "Intel Xeon Scalable (Emerald Rapids)", "Yes", "GPU instance", "", "Intel AMX", ""
    ),
    "gr6": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "GPU instance", "8", "AMD Turbo; AVX; AVX2", ""
    ),
    "gr6f": _FamilyFacts(
        "AMD EPYC 7R13 Processor",
        "Yes",
        "GPU instance",
        "8",
        "AMD Turbo; AVX; AVX2",
        "1 x 450 NVMe SSD",
    ),
    "h1": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "Storage optimized",
        "4",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "",
    ),
    "hpc7g": _FamilyFacts(
        "AWS Graviton3 Processor", "Yes", "Compute optimized", "", "", "EBS only"
    ),
    "i2": _FamilyFacts(
        "Intel Xeon E5-2670 v2 (Ivy Bridge)",
        "No",
        "Storage optimized",
        "7.625",
        "Intel AVX; Intel Turbo",
        "",
    ),
    "i3": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "Storage optimized",
        "7.625",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "",
    ),
    "i3en": _FamilyFacts(
        "Intel Xeon Platinum 8175",
        "Yes",
        "Storage optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "i4g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Storage optimized", "8", "", ""),
    "i4i": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Storage optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "i7i": _FamilyFacts(
        "Intel Xeon Scalable (Emerald Rapids)",
        "Yes",
        "Storage optimized",
        "8",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "i7ie": _FamilyFacts(
        "Intel Xeon Scalable (Emerald Rapids)",
        "Yes",
        "Storage optimized",
        "8",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "i8g": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Storage optimized", "8", "", ""),
    "i8ge": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Storage optimized", "8", "", ""),
    "i9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Storage optimized", "8", "", ""),
    "i9ge": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Storage optimized", "8", "", ""),
    "im4gn": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Storage optimized", "4", "", ""),
    "inf1": _FamilyFacts(
        "Intel Xeon Platinum 8275CL (Cascade Lake)",
        "Yes",
        "Machine Learning ASIC Instances",
        "2",
        "",
        "EBS only",
    ),
    "inf2": _FamilyFacts(
        "AMD EPYC 7R13 Processor",
        "Yes",
        "Machine Learning ASIC Instances",
        "4",
        "AMD Turbo; AVX; AVX2",
        "EBS only",
    ),
    "is4gen": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Storage optimized", "6", "", ""),
    "m1": _FamilyFacts("Intel Xeon Family", "No", "General purpose", "3.75", "", ""),
    "m2": _FamilyFacts("Intel Xeon Family", "No", "Memory optimized", "4.275", "", ""),
    "m3": _FamilyFacts(
        "Intel Xeon E5-2670 v2 (Ivy Bridge/Sandy Bridge)",
        "No",
        "General purpose",
        "3.75",
        "Intel AVX; Intel Turbo",
        "",
    ),
    "m4": _FamilyFacts(
        "Intel Xeon E5-2676 v3 (Haswell)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "m5": _FamilyFacts(
        "Intel Xeon Platinum 8175",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "m5a": _FamilyFacts(
        "AMD EPYC 7571", "Yes", "General purpose", "4", "AVX; AVX2; AMD Turbo", "EBS only"
    ),
    "m5ad": _FamilyFacts(
        "AMD EPYC 7571", "Yes", "General purpose", "4", "AVX; AVX2; AMD Turbo", ""
    ),
    "m5d": _FamilyFacts(
        "Intel Xeon Platinum 8175",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "m5dn": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)", "Yes", "General purpose", "4", "", ""
    ),
    "m5n": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)", "Yes", "General purpose", "4", "", "EBS only"
    ),
    "m5zn": _FamilyFacts(
        "Intel Xeon Platinum 8252",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "m6a": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "General purpose", "4", "AMD Turbo; AVX; AVX2", "EBS only"
    ),
    "m6g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m6gd": _FamilyFacts("AWS Graviton2 Processor", "Yes", "General purpose", "4", "", ""),
    "m6i": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "m6id": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "m6idn": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "m6in": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "m7a": _FamilyFacts(
        "AMD EPYC 9R14 Processor",
        "Yes",
        "General purpose",
        "4",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "m7g": _FamilyFacts("AWS Graviton3 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m7gd": _FamilyFacts("AWS Graviton3 Processor", "Yes", "General purpose", "4", "", ""),
    "m7i": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m7i-flex": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m8a": _FamilyFacts(
        "AMD EPYC 9R45 Processor",
        "Yes",
        "General purpose",
        "4",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "m8azn": _FamilyFacts(
        "AMD EPYC 9575F", "Yes", "General purpose", "4", "AMD Turbo; AVX; AVX2; AVX512", "EBS only"
    ),
    "m8g": _FamilyFacts("AWS Graviton4 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m8gb": _FamilyFacts("AWS Graviton4 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m8gd": _FamilyFacts("AWS Graviton4 Processor", "Yes", "General purpose", "4", "", ""),
    "m8gn": _FamilyFacts("AWS Graviton4 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m8i": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m8i-flex": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m8ib": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m8id": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "m8idb": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "m8idn": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "m8in": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m8ine": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "m9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "m9gd": _FamilyFacts("AWS Graviton5 Processor", "Yes", "General purpose", "4", "", ""),
    "p2": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "GPU instance",
        "",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "p3": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "GPU instance",
        "7.625",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "p3dn": _FamilyFacts(
        "Intel Xeon Platinum 8175 (Skylake)",
        "Yes",
        "GPU instance",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "2 x 900 NVMe SSD",
    ),
    "p4d": _FamilyFacts(
        "Intel Xeon Platinum 8275L",
        "Yes",
        "GPU instance",
        "12",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "8 x 1000 SSD",
    ),
    "p4de": _FamilyFacts(
        "Intel Xeon Platinum 8275L",
        "Yes",
        "GPU instance",
        "12",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "8 x 1000 SSD",
    ),
    "p5": _FamilyFacts(
        "AMD EPYC 7R13 Processor", "Yes", "GPU instance", "", "AMD Turbo; AVX; AVX2", ""
    ),
    "p5e": _FamilyFacts(
        "AMD EPYC 7R13 Processor",
        "Yes",
        "GPU instance",
        "",
        "AMD Turbo; AVX; AVX2",
        "8 x 3840 GB SSD",
    ),
    "p5en": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "GPU instance",
        "",
        "Intel AMX",
        "8 x 3840 NVMe SSD",
    ),
    "p6-b200": _FamilyFacts(
        "Intel Xeon Scalable (Emerald Rapids)",
        "Yes",
        "GPU instance",
        "",
        "Intel AMX",
        "8 x 3840 NVMe SSD",
    ),
    "p6-b300": _FamilyFacts(
        "Intel Xeon Scalable (Emerald Rapids)",
        "Yes",
        "GPU instance",
        "",
        "Intel AMX; Intel AVX512; Intel Turbo",
        "8 x 3840 NVMe SSD",
    ),
    "r3": _FamilyFacts(
        "Intel Xeon E5-2670 v2 (Ivy Bridge)",
        "No",
        "Memory optimized",
        "7.625",
        "Intel AVX; Intel Turbo",
        "",
    ),
    "r4": _FamilyFacts(
        "Intel Xeon E5-2686 v4 (Broadwell)",
        "Yes",
        "Memory optimized",
        "7.625",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "r5": _FamilyFacts(
        "Intel Xeon Platinum 8175",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r5a": _FamilyFacts(
        "AMD EPYC 7571", "Yes", "Memory optimized", "8", "AVX; AVX2; AMD Turbo", "EBS only"
    ),
    "r5ad": _FamilyFacts(
        "AMD EPYC 7571", "Yes", "Memory optimized", "8", "AVX; AVX2; AMD Turbo", ""
    ),
    "r5b": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r5d": _FamilyFacts(
        "Intel Xeon Platinum 8175",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "r5dn": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)", "Yes", "Memory optimized", "8", "", ""
    ),
    "r5n": _FamilyFacts(
        "Intel Xeon Platinum 8259 (Cascade Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r6a": _FamilyFacts(
        "AMD EPYC 7R13 Processor",
        "Yes",
        "Memory optimized",
        "8",
        "AMD Turbo; AVX; AVX2",
        "EBS only",
    ),
    "r6g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r6gd": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Memory optimized", "8", "", ""),
    "r6i": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r6id": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "r6idn": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "r6in": _FamilyFacts(
        "Intel Xeon 8375C (Ice Lake)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r7a": _FamilyFacts(
        "AMD EPYC 9R14 Processor",
        "Yes",
        "Memory optimized",
        "8",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "r7g": _FamilyFacts("AWS Graviton3 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r7gd": _FamilyFacts("AWS Graviton3 Processor", "Yes", "Memory optimized", "8", "", ""),
    "r7i": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "r7iz": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "r8a": _FamilyFacts(
        "AMD EPYC 9R45 Processor",
        "Yes",
        "Memory optimized",
        "8",
        "AMD Turbo; AVX; AVX2; AVX512",
        "EBS only",
    ),
    "r8g": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r8gb": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r8gd": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Memory optimized", "8", "", ""),
    "r8gn": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r8i": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "r8i-flex": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "r8ib": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "r8id": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "r8idb": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "r8idn": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "",
    ),
    "r8in": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "r9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Memory optimized", "8", "", "EBS only"),
    "r9gd": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Memory optimized", "8", "", ""),
    "t1": _FamilyFacts("Variable", "No", "Micro instances", "2.452", "", "EBS only"),
    "t2": _FamilyFacts(
        "Intel Xeon Family", "Yes", "General purpose", "4", "Intel AVX; Intel Turbo", "EBS only"
    ),
    "t3": _FamilyFacts(
        "Intel Skylake E5 2686 v5",
        "Yes",
        "General purpose",
        "4",
        "AVX; AVX2; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "t3a": _FamilyFacts(
        "AMD EPYC 7571", "Yes", "General purpose", "4", "AVX; AVX2; AMD Turbo", "EBS only"
    ),
    "t4g": _FamilyFacts("AWS Graviton2 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "t8i": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "General purpose",
        "4",
        "Intel AMX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "t9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "General purpose", "4", "", "EBS only"),
    "trn1": _FamilyFacts(
        "Intel Xeon Scalable (Icelake)",
        "Yes",
        "Machine Learning ASIC Instances",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "trn1n": _FamilyFacts(
        "Intel Xeon Scalable (Icelake)",
        "Yes",
        "Machine Learning ASIC Instances",
        "4",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "4 x 1900 NVMe SSD",
    ),
    "u-12tb1": _FamilyFacts(
        "Intel Xeon Scalable (Skylake)",
        "No",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "u-18tb1": _FamilyFacts(
        "Intel Xeon Platinum 8280L (Cascade Lake)",
        "No",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "u-24tb1": _FamilyFacts(
        "Intel Xeon Platinum 8280L (Cascade Lake)",
        "No",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "u-3tb1": _FamilyFacts(
        "Intel Xeon Scalable (Skylake)",
        "Yes",
        "Memory optimized",
        "",
        "AVX2; Intel AVX; Intel AVX2",
        "EBS only",
    ),
    "u-6tb1": _FamilyFacts(
        "Intel Xeon Scalable (Skylake)",
        "Yes",
        "Memory optimized",
        "",
        "AVX; Intel AVX; Intel AVX2",
        "EBS only",
    ),
    "u-9tb1": _FamilyFacts(
        "Intel Xeon Scalable (Skylake)",
        "No",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "EBS only",
    ),
    "u7i-12tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "u7i-6tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "u7i-8tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "u7in-16tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "u7in-24tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "u7in-32tb": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids)",
        "Yes",
        "Memory optimized",
        "",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "vt1": _FamilyFacts(
        "Intel Xeon Platinum 8259CL",
        "Yes",
        "Media Accelerator Instances",
        "2",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "x1": _FamilyFacts(
        "High Frequency Intel Xeon E7-8880 v3 (Haswell)",
        "Yes",
        "Memory optimized",
        "15.25",
        "Intel AVX; Intel AVX2; Intel Turbo",
        "",
    ),
    "x1e": _FamilyFacts(
        "High Frequency Intel Xeon E7-8880 v3 (Haswell)",
        "Yes",
        "Memory optimized",
        "30.5",
        "Intel AVX; Intel AVX2",
        "",
    ),
    "x2gd": _FamilyFacts("AWS Graviton2 Processor", "Yes", "Memory optimized", "16", "", ""),
    "x2idn": _FamilyFacts(
        "Intel Xeon Scalable (Icelake)",
        "Yes",
        "Memory optimized",
        "16",
        "AVX; Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "x2iedn": _FamilyFacts(
        "Intel Xeon Scalable (Icelake)",
        "Yes",
        "Memory optimized",
        "32",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
    "x2iezn": _FamilyFacts(
        "Intel Xeon Platinum 8252",
        "Yes",
        "Memory optimized",
        "32",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "EBS only",
    ),
    "x8g": _FamilyFacts("AWS Graviton4 Processor", "Yes", "Memory optimized", "16", "", "EBS only"),
    "x8i": _FamilyFacts(
        "Intel Xeon Scalable (Granite Rapids)",
        "Yes",
        "Memory optimized",
        "16",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo; Intel AMX",
        "EBS only",
    ),
    "x9g": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Memory optimized", "16", "", "EBS only"),
    "x9gd": _FamilyFacts("AWS Graviton5 Processor", "Yes", "Memory optimized", "16", "", ""),
    "z1d": _FamilyFacts(
        "Intel Xeon Platinum 8151",
        "Yes",
        "Memory optimized",
        "8",
        "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "",
    ),
}

_RDS_FAMILIES: Final[dict[str, _FamilyFacts]] = {
    "c6gd": _FamilyFacts("AWS Graviton2", "Yes", "Compute optimized", "2"),
    "m1": _FamilyFacts("Intel Xeon Family", "No", "General purpose", ""),
    "m2": _FamilyFacts("Intel Xeon Family", "No", "Memory optimized", "4.275"),
    "m3": _FamilyFacts(
        "Intel Xeon E5-2670 v2 (Ivy Bridge/Sandy Bridge)", "No", "General purpose", "3.75"
    ),
    "m4": _FamilyFacts("Intel Xeon E5-2676 v3 (Haswell)", "No", "General purpose", "4"),
    "m5": _FamilyFacts("Intel Xeon Platinum 8175", "Yes", "General purpose", "4"),
    "m5d": _FamilyFacts("Intel Xeon Platinum 8175", "Yes", "General purpose", "4"),
    "m6g": _FamilyFacts("AWS Graviton2", "Yes", "General purpose", "4"),
    "m6gd": _FamilyFacts("AWS Graviton2", "Yes", "General purpose", "4"),
    "m6i": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "General purpose", "4"),
    "m6id": _FamilyFacts("Intel Xeon 8375", "Yes", "General purpose", "4"),
    "m6idn": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "General purpose", "4"),
    "m6in": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "General purpose", "4"),
    "m7g": _FamilyFacts("AWS Graviton3", "Yes", "General purpose", "4"),
    "m7i": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids 8488C)", "Yes", "General purpose", "4"
    ),
    "m8a": _FamilyFacts("5th Generation AMD EPYC", "Yes", "General purpose", "4"),
    "m8g": _FamilyFacts("AWS Graviton4", "Yes", "General purpose", "4"),
    "m8gd": _FamilyFacts("AWS Graviton4", "Yes", "General purpose", "4"),
    "m8i": _FamilyFacts("Intel Xeon Scalable (Granite Rapids)", "Yes", "General purpose", "4"),
    "m8id": _FamilyFacts("Intel Xeon Scalable (Granite Rapids)", "Yes", "General purpose", "4"),
    "m9g": _FamilyFacts("AWS Graviton5", "Yes", "General purpose", "4"),
    "r3": _FamilyFacts("Intel Xeon E5-2670 v2 (Ivy Bridge)", "No", "Memory optimized", "7.625"),
    "r4": _FamilyFacts("Intel Xeon E5-2686 v4 (Broadwell)", "No", "Memory optimized", "7.625"),
    "r5": _FamilyFacts("Intel Xeon Platinum 8175", "Yes", "Memory optimized", "8"),
    "r5b": _FamilyFacts("Intel Xeon Platinum 8000 series", "Yes", "Memory optimized", "8"),
    "r5d": _FamilyFacts("Intel Xeon Platinum 8175", "Yes", "Memory optimized", "8"),
    "r6g": _FamilyFacts("AWS Graviton2", "Yes", "Memory optimized", "8"),
    "r6gd": _FamilyFacts("AWS Graviton2", "Yes", "Memory optimized", "8"),
    "r6i": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "8"),
    "r6id": _FamilyFacts("Intel Xeon 8375", "Yes", "Memory optimized", "8"),
    "r6idn": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "8"),
    "r6in": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "8"),
    "r7g": _FamilyFacts("AWS Graviton3", "Yes", "Memory optimized", "8"),
    "r7i": _FamilyFacts(
        "Intel Xeon Scalable (Sapphire Rapids 8488C)", "Yes", "Memory optimized", "8"
    ),
    "r8a": _FamilyFacts("5th Generation AMD EPYC", "Yes", "Memory optimized", "8"),
    "r8g": _FamilyFacts("AWS Graviton4", "Yes", "Memory optimized", "8"),
    "r8gd": _FamilyFacts("", "Yes", "Memory optimized", "8"),
    "r8i": _FamilyFacts("Intel Xeon Scalable (Granite Rapids)", "Yes", "Memory optimized", "8"),
    "r8id": _FamilyFacts("Intel Xeon Scalable (Granite Rapids)", "Yes", "General purpose", "8"),
    "r9g": _FamilyFacts("AWS Graviton5", "Yes", "Memory optimized", "8"),
    "t1": _FamilyFacts("Variable", "No", "Micro instances", "2.452"),
    "t2": _FamilyFacts("Intel Xeon Family", "No", "General purpose", "4"),
    "t3": _FamilyFacts("Intel Skylake E5 2686 v5 (2.5 GHz)", "Yes", "General purpose", "4"),
    "t4g": _FamilyFacts("AWS Graviton2", "Yes", "General purpose", "4"),
    "x1": _FamilyFacts("Intel Xeon E7-8880 v3", "Yes", "Memory optimized", "15.25"),
    "x1e": _FamilyFacts("Intel Xeon E7-8880 v3", "Yes", "Memory optimized", "30.5"),
    "x2g": _FamilyFacts("AWS Graviton2", "Yes", "Memory optimized", "16"),
    "x2idn": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "16"),
    "x2iedn": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "32"),
    "x2iezn": _FamilyFacts("Intel Xeon Scalable Cascade Lake", "Yes", "Memory optimized", "32"),
    "x2m": _FamilyFacts("Intel Xeon Scalable Ice Lake", "Yes", "Memory optimized", "32"),
    "z1d": _FamilyFacts("Intel Xeon Platinum 8151", "Yes", "Memory optimized", "8"),
}


def _put(attributes: dict[str, str], key: str, value: str) -> None:
    """Store a non-empty product attribute."""
    if value:
        attributes[key] = value


def _strip_usage_prefix(usage_type: str) -> str:
    """Remove leading region/geography prefixes from a usage type.

    Handles short prefixes (``USW2-``, ``EU-``, ``USE1-``), full region names
    used by KMS (``us-east-1-``), and the two-prefix inter-region transfer
    spellings (``USE1-USE2-AWS-Out-Bytes``).
    """
    value = usage_type.strip()
    for _ in range(3):
        match = _FULL_USAGE_PREFIX.match(value)
        if match is not None and match.end() < len(value):
            value = value[match.end() :]
            continue
        match = _FULL_USAGE_PREFIX_ALT.match(value)
        if match is not None and match.end() < len(value):
            value = value[match.end() :]
            continue
        head, sep, tail = value.partition("-")
        if sep and tail and head in _USAGE_SHORT_PREFIXES:
            value = tail
            continue
        break
    return value


def _location_name(region: str) -> str:
    """Return AWS's price-list display name for a region code."""
    return _PRICE_LIST_LOCATION_OVERRIDES.get(region, REGION_DISPLAY_NAMES.get(region, region))


def _is_data_transfer(base: str) -> bool:
    """Whether a usage type is an AWS data-transfer meter."""
    if base.startswith("DataTransfer-") and "Bytes" in base:
        return True
    return bool(re.search(r"(?:^|-)AWS-(?:In|Out)-(?:A)?Bytes(?:-|$)", base))


def _internet_egress(code: str, raw_usage: str, base: str, region: str) -> TransferEndpoints | None:
    """Return the endpoints of an internet data-transfer row, or ``None`` for other rows.

    AWS's price list sends ``DataTransfer-Out-Bytes`` from a region to
    ``External``. CloudFront's meter of the same name starts at the edge
    geography in its usage-type prefix instead, which has no region code.
    """
    if base != "DataTransfer-Out-Bytes":
        return None
    source_region: str | None
    if code == CLOUDFRONT_PRODUCT_CODE:
        geography = edge_geography(code, raw_usage)
        if geography is None:
            return None
        location, location_type, source_region = geography.name, EDGE_LOCATION_TYPE, None
    elif region:
        location, location_type, source_region = _location_name(region), "AWS Region", region
    else:
        return None
    return TransferEndpoints(
        location, location_type, source_region, _INTERNET_LOCATION, _INTERNET_LOCATION_TYPE, None
    )


def _transfer_type(base: str) -> str:
    """Return AWS's ``transferType`` for a data-transfer usage type."""
    if "Regional" in base and base.startswith("DataTransfer"):
        return "IntraRegion"
    if base.startswith("DataTransfer"):
        if "Out" in base:
            return "AWS Outbound"
        if "In" in base:
            return "AWS Inbound"
    if "AWS-Out-" in base or base.endswith("-Out-Bytes"):
        return "InterRegion Outbound"
    if "AWS-In-" in base or base.endswith("-In-Bytes"):
        return "InterRegion Inbound"
    return ""


def _split_type(instance_type: str) -> tuple[str, str]:
    """Split an instance type into ``(family code, size)``.

    Handles EC2 ``m5.large``, RDS ``db.r6g.2xlarge``, ElastiCache
    ``cache.r6g.large``, OpenSearch ``r6g.large.search`` and Redshift
    ``ra3.4xlarge``. Variant suffixes stay in the size so formulas that do not
    cover them return nothing instead of a wrong value.
    """
    value = instance_type.strip()
    if not value:
        return "", ""
    if value.endswith(".search"):
        value = value[:-7]
    parts = value.split(".")
    if parts[0] in ("db", "cache") and len(parts) >= 2:
        return parts[1], ".".join(parts[2:])
    return parts[0], ".".join(parts[1:])


def _rds_size(size: str) -> str:
    """Expand RDS's abbreviated class sizes (``xl``, ``2xl``...) to EC2 names."""
    if size == "xl":
        return "xlarge"
    if size.endswith("xl") and size[:-2].isdigit():
        return f"{size[:-2]}xlarge"
    return size


def _size_factor(size: str) -> Decimal | None:
    """Return the standard size factor relative to ``large == 2``."""
    if size in _SIZE_FACTORS:
        return _SIZE_FACTORS[size]
    match = re.fullmatch(r"metal-(\d+)xl", size)
    if match is not None:
        return Decimal(4 * int(match.group(1)))
    return None


def _decimal_text(value: Decimal) -> str:
    """Format a decimal without trailing zeros or scientific notation."""
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(normalized.to_integral_value())
    return format(normalized, "f")


def _vcpu_for(
    family: str,
    size: str,
    *,
    omit_families: frozenset[str] = frozenset(),
) -> str | None:
    """Derive vCPU count for a family/size, or ``None`` when not safe.

    The standard formula is ``vcpu == size factor``. A handful of burstable
    and legacy families have documented exceptions; everything else that does
    not match a clean integer factor is omitted rather than guessed.
    """
    if family in omit_families:
        return None
    if family in {"t3", "t3a", "t4g", "t8i", "t9g"} and size in {
        "nano",
        "micro",
        "small",
        "medium",
    }:
        return "2"
    if family == "t2":
        if size in {"nano", "micro", "small"}:
            return "1"
        if size in {"medium", "large"}:
            return "2"
    if family == "t1" and size == "micro":
        return "1"
    if family == "c1":
        return {"medium": "2", "xlarge": "8"}.get(size)
    if family == "m2":
        factor = _size_factor(size)
        if factor is None:
            return None
        half = factor / 2
        return _decimal_text(half) if half == half.to_integral_value() else None
    if family in {"c4", "d2"} and size == "8xlarge":
        return "36"
    if family == "ultrawarm1":
        return {"medium": "2", "large": "16"}.get(size)
    factor = _size_factor(size)
    if factor is None or factor != factor.to_integral_value():
        return None
    return str(int(factor))


def _memory_from_unit(memory_per_unit: str, size: str) -> str:
    """Derive an AWS ``N GiB`` memory string from the family unit and size."""
    if not memory_per_unit:
        return ""
    factor = _size_factor(size)
    if factor is None:
        return ""
    return f"{_decimal_text(Decimal(memory_per_unit) * factor)} GiB"


def _parse_ec2_operation(operation: str) -> tuple[str, str]:
    """Strip Spot and ``:box`` operation suffixes; return (base, license note)."""
    value = operation.strip()
    box_license = ""
    while value:
        if value.endswith(":box"):
            value = value[:-4]
            box_license = "License Included - Infrastructure"
            continue
        match = _EC2_SPOT_SUFFIX.search(value)
        if match is not None:
            value = value[: match.start()]
            continue
        break
    return value, box_license


def _apply_ec2_instance(
    attributes: dict[str, str],
    base: str,
    operation: str,
    instance_type: str,
    operating_system: str,
    tenancy: str,
) -> str | None:
    """Fill instance attributes for an EC2 instance-hour row."""
    family, size = _split_type(instance_type)
    if not family and ":" in base:
        family, size = _split_type(base.split(":", 1)[1])
    _put(attributes, "instance_type_family", family)

    op_base, box_license = _parse_ec2_operation(operation)
    info = _EC2_OPERATIONS.get(op_base)
    if info is not None:
        _put(attributes, "operating_system", operating_system or info[0])
        _put(attributes, "pre_installed_sw", info[1])
        _put(attributes, "license_model", box_license or info[2])
    else:
        _put(attributes, "operating_system", operating_system)
        _put(attributes, "license_model", box_license)

    if tenancy:
        _put(attributes, "tenancy", tenancy)
    elif base.startswith("Dedicated"):
        _put(attributes, "tenancy", "Dedicated")
    elif base.startswith("HostBoxUsage"):
        _put(attributes, "tenancy", "Host")
    elif base.startswith(("BoxUsage", "SpotUsage", RESERVATION_USAGE, UNUSED_RESERVATION_USAGE)):
        _put(attributes, "tenancy", "Shared")

    if base.startswith("DedicatedRes"):
        _put(attributes, "capacitystatus", "AllocatedCapacityReservation")
    elif base.startswith((RESERVATION_USAGE, UNUSED_RESERVATION_USAGE)):
        unused = base.startswith(UNUSED_RESERVATION_USAGE)
        _put(
            attributes,
            "capacitystatus",
            "UnusedCapacityReservation" if unused else "AllocatedCapacityReservation",
        )
        _put(attributes, "marketoption", "OnDemand")
    elif base.startswith(("BoxUsage", "SpotUsage", "DedicatedUsage", "HostBoxUsage")):
        _put(attributes, "capacitystatus", "Used")
        _put(attributes, "marketoption", "Spot" if base.startswith("SpotUsage") else "OnDemand")

    record = _EC2_FAMILIES.get(family)
    if record is None:
        return None
    type_key = f"{family}.{size}" if size else ""
    _put(attributes, "physical_processor", _EC2_PROCESSOR_OVERRIDES.get(type_key, record.processor))
    _put(attributes, "current_generation", record.generation)
    _put(attributes, "processor_features", record.features)
    _put(attributes, "processor_architecture", "64-bit")
    _put(attributes, "storage", record.storage)
    _put(attributes, "vcpu", _vcpu_for(family, size) or "")
    _put(attributes, "gpu", _EC2_GPU_COUNTS.get(family, {}).get(size, ""))
    _put(attributes, "memory", _memory_from_unit(record.memory_per_unit, size))
    return record.family


def _ebs_volume_type(base: str, volume_type: str) -> str:
    """Return the EBS volume-type key for a volume/IOPS/throughput row."""
    if volume_type.strip():
        vt = volume_type.strip().lower()
        return "standard" if vt == "magnetic" else vt
    suffix = base.split(".", 1)[1] if "." in base else ""
    if not suffix:
        return "standard"
    parts = [
        part
        for part in suffix.split(".")
        if not part.upper().startswith("MULTI_AZ") and not part.lower().startswith("tier")
    ]
    if not parts:
        return "standard"
    candidate = parts[-1].lower()
    return "io1" if candidate == "piops" else candidate


def _apply_ec2_ebs(attributes: dict[str, str], base: str, volume_type: str) -> str | None:
    """Fill attributes for EBS storage, IOPS and throughput rows."""
    vt = _ebs_volume_type(base, volume_type)
    info = _EBS_VOLUME_INFO.get(vt)
    if base.startswith("EBS:VolumeP-IOPS"):
        _put(attributes, "volume_api_name", info[2] if info else "")
        tier_match = re.search(r"tier(\d+)", base)
        group = f"EBS IOPS Tier {tier_match.group(1)}" if tier_match else "EBS IOPS"
        _put(attributes, "group", group)
        _put(attributes, "group_description", "IOPS")
        return "System Operation"
    if base.startswith("EBS:VolumeP-Throughput"):
        _put(attributes, "volume_api_name", info[2] if info else "")
        _put(attributes, "group", "EBS Throughput")
        _put(attributes, "group_description", "Charge per Provisioned mbps")
        return "Provisioned Throughput"
    if base.startswith("EBS:VolumeIOUsage"):
        _put(attributes, "volume_api_name", info[2] if info else "standard")
        _put(attributes, "group", "EBS I/O Requests")
        _put(attributes, "group_description", "Input/Output Operation")
        return "System Operation"
    if base.startswith(("EBS:VolumeUsage", "EBS:VolumeConsumedUsage")):
        if info is not None:
            _put(attributes, "volume_type", info[0])
            _put(attributes, "storage_media", info[1])
            _put(attributes, "volume_api_name", info[2])
        tier_match = re.search(r"tier(\d+)", base)
        _put(
            attributes,
            "group",
            f"EBS Storage Tier{tier_match.group(1)}" if tier_match else "EBS Storage",
        )
        return "Storage"
    if "Snapshot" in base:
        _put(attributes, "group", "EBS Snapshot")
        return "Storage Snapshot"
    if base.startswith("EBS:TimeBasedSnapshotCopy"):
        tier_match = re.search(r"tier(\d+)", base)
        group = (
            f"EBS Time Based Copy Tier {tier_match.group(1)}"
            if tier_match
            else "EBS Time Based Copy"
        )
        _put(attributes, "group", group)
        return "System Operation"
    return None


def _apply_ec2(
    attributes: dict[str, str],
    base: str,
    operation: str,
    instance_type: str,
    volume_type: str,
    operating_system: str,
    tenancy: str,
) -> tuple[str | None, str | None]:
    """Resolve an AmazonEC2 row into (product_family, instance_family)."""
    if base.startswith("EBS:"):
        return _apply_ec2_ebs(attributes, base, volume_type), None
    if base.startswith(("NatGateway", "RegionalNatGateway")):
        _put(attributes, "group", "NGW:NatGateway")
        if "Hours" in base:
            _put(attributes, "group_description", "Hourly charge for NAT Gateways")
        elif "Prvd-Gbps" in base:
            _put(
                attributes,
                "group_description",
                "Per hour and per Gbps charge for NAT Gateways with provisioned bandwidth",
            )
        elif "Prvd-Bytes" in base:
            _put(
                attributes,
                "group_description",
                "Charge for per GB data processed by NAT Gateways with provisioned bandwidth",
            )
        else:
            _put(attributes, "group_description", "Charge for per GB data processed by NatGateways")
        return "NAT Gateway", None
    if _is_data_transfer(base):
        _put(attributes, "transfer_type", _transfer_type(base))
        return "Data Transfer", None
    if (
        instance_type
        or base.startswith("BoxUsage")
        or base.startswith("SpotUsage")
        or base.startswith("DedicatedUsage")
        or base.startswith("DedicatedRes")
        or base.startswith("HostBoxUsage")
        or operation.strip().startswith("RunInstances")
    ):
        return "Compute Instance", _apply_ec2_instance(
            attributes, base, operation, instance_type, operating_system, tenancy
        )
    return None, None


def _apply_elb(
    attributes: dict[str, str],
    base: str,
    operation: str,
    lb_type: str,
) -> str | None:
    """Fill ELB attributes; return the product family."""
    kind = lb_type.strip().lower()
    if not kind:
        if operation.endswith(":Application"):
            kind = "application"
        elif operation.endswith(":Network"):
            kind = "network"
        elif operation.endswith(":Gateway"):
            kind = "gateway"
        elif operation.endswith(":Envoy"):
            kind = "envoy"
        elif operation == "LoadBalancing":
            kind = "classic"
    lcu = "LCU" in base
    if kind == "envoy":
        family = "Load Balancer-Envoy" if lcu else "LoadBalancer-Envoy"
    elif kind == "network":
        family = "Load Balancer-Network"
    elif kind == "gateway":
        family = "Load Balancer-Gateway"
    elif kind == "classic":
        family = "Load Balancer"
    elif kind == "application":
        family = "Load Balancer-Application"
    else:
        family = None
    _put(attributes, "group", "ELB:Balancing")
    descriptions: dict[tuple[str, bool], str] = {
        ("application", False): "LoadBalancer hourly usage by Application Load Balancer",
        ("application", True): "Used Application Load Balancer capacity units-hr",
        ("network", False): "LoadBalancer hourly usage by Network Load Balancer",
        ("network", True): "Used Network Load Balancer capacity units-hr",
        ("gateway", False): "LoadBalancer hourly usage by Gateway Load Balancer",
        ("gateway", True): "Used Gateway Load Balancer capacity units-hr",
        ("classic", False): "LoadBalancer hourly usage by Classic Load Balancer",
        ("envoy", False): "ELB for Envoy load balancer hourly usage",
        ("envoy", True): "ELB for Envoy load balancer capacity units-hr",
    }
    _put(attributes, "group_description", descriptions.get((kind, lcu), ""))
    return family


def _apply_rds(
    attributes: dict[str, str],
    base: str,
    operation: str,
    instance_type: str,
    volume_type: str,
    engine: str,
    multi_az: bool,
) -> tuple[str | None, str | None]:
    """Resolve an AmazonRDS row into (product_family, instance_family)."""
    lower = base.lower()
    if base.startswith("Aurora:"):
        return _apply_aurora(attributes, base, operation), None
    if "charged" in lower or "backup" in lower:
        family = "Storage Snapshot"
    elif "throughput" in lower:
        family = "Provisioned Throughput"
    elif "storage" in lower:
        family = "Database Storage"
    elif "iops" in lower:
        family = "Provisioned IOPS"
    elif any(
        token in base for token in ("InstanceUsage", "Multi-AZUsage", "MirrorUsage", "UnusedBox")
    ) or base.startswith("HeavyUsage:"):
        family = "Database Instance"
    else:
        family = None

    code: int | None = None
    match = _RDS_OPERATION_CODE.match(operation.strip())
    if match is not None:
        code = int(match.group(1))
    profile = _RDS_ENGINES.get(code) if code is not None else None
    engine_override = engine.strip().lower()
    if engine_override:
        alias = _RDS_ENGINE_ALIASES.get(engine_override)
        if alias is not None:
            code = alias
            profile = _RDS_ENGINES.get(alias)
    if code is not None:
        _put(attributes, "engine_code", str(code))
    if profile is not None:
        _put(attributes, "database_engine", profile[0])
        _put(attributes, "database_edition", profile[1])
        _put(attributes, "license_model", profile[2])
    is_multi_az = multi_az or "multi-az" in lower or base.startswith("MirrorUsage")
    _put(attributes, "deployment_option", "Multi-AZ" if is_multi_az else "Single-AZ")

    if family in ("Database Storage", "Provisioned IOPS", "Provisioned Throughput"):
        vt = _rds_volume_type(base, volume_type)
        info = _RDS_VOLUME_INFO.get(vt)
        if info is not None:
            _put(attributes, "volume_type", info[0])
            if family == "Database Storage":
                _put(attributes, "storage_media", info[1])
            _put(attributes, "volume_api_name", info[2])
            if family == "Provisioned IOPS":
                _put(attributes, "group", "RDS-PIOPS")
                _put(attributes, "group_description", _RDS_IOPS_DESCRIPTIONS.get(vt, ""))
    elif family == "Storage Snapshot":
        _put(attributes, "storage_media", "AmazonS3")

    if family != "Database Instance":
        return family, None

    type_text = instance_type.strip()
    if not type_text and ":" in base:
        type_text = base.split(":", 1)[1]
    fam_code, size = _split_type(type_text)
    size = _rds_size(size)
    _put(attributes, "instance_type_family", fam_code)
    record = _RDS_FAMILIES.get(fam_code)
    if record is None:
        return family, None
    rds_type = f"{fam_code}.{size}" if size else ""
    _put(
        attributes,
        "physical_processor",
        _EC2_PROCESSOR_OVERRIDES.get(rds_type, record.processor),
    )
    _put(attributes, "current_generation", record.generation)
    _put(attributes, "vcpu", _vcpu_for(fam_code, size, omit_families=_RDS_VCPU_OMIT_FAMILIES) or "")
    _put(attributes, "memory", _memory_from_unit(record.memory_per_unit, size))
    ec2_record = _EC2_FAMILIES.get(fam_code)
    if ec2_record is not None and ec2_record.storage:
        _put(
            attributes,
            "storage",
            _EC2_FAMILY_RDS_STORAGE.get(ec2_record.storage, ec2_record.storage),
        )
    return family, record.family


def _apply_aurora(attributes: dict[str, str], base: str, operation: str) -> str | None:
    """Fill attributes of an ``Aurora:`` usage type; return the product family."""
    match = _RDS_OPERATION_CODE.match(operation.strip())
    profile = _RDS_ENGINES.get(int(match.group(1))) if match is not None else None
    if match is not None and profile is not None:
        _put(attributes, "engine_code", str(int(match.group(1))))
        _put(attributes, "database_engine", profile[0])
        _put(attributes, "license_model", profile[2])
    else:
        # The bare operation: one price for every engine.
        _put(attributes, "database_engine", "Any")
    if base.startswith("Aurora:ServerlessV2"):
        return "ServerlessV2"
    if base == "Aurora:StorageIOUsage":
        _put(attributes, "group", "Aurora I/O Operation")
        return "System Operation"
    _put(attributes, "deployment_option", "Single-AZ")
    if base == "Aurora:BackupUsage":
        _put(attributes, "storage_media", "AmazonS3")
        return "Storage Snapshot"
    io_optimized = base == "Aurora:IO-OptimizedStorageUsage"
    _put(
        attributes,
        "volume_type",
        "IO Optimized-Aurora" if io_optimized else "General Purpose-Aurora",
    )
    return "Database Storage"


def _rds_volume_type(base: str, volume_type: str) -> str:
    """Return the RDS storage-type key for a storage/IOPS row."""
    if volume_type.strip():
        return volume_type.strip().lower()
    lower = base.lower()
    if "gp3" in lower:
        return "gp3"
    if "gp2" in lower:
        return "gp2"
    if "io2" in lower:
        return "io2"
    if "io1" in lower or "piops" in lower:
        return "io1"
    return ""


def _apply_elasticache(
    attributes: dict[str, str],
    base: str,
    operation: str,
    instance_type: str,
    engine: str,
) -> tuple[str | None, str | None]:
    """Resolve an AmazonElastiCache row into (product_family, instance_family)."""
    if engine.strip():
        key = engine.strip().lower()
        cache_engine = {"redis": "Redis", "memcached": "Memcached", "valkey": "Valkey"}.get(
            key, engine.strip()
        )
    else:
        suffix = operation.strip().partition(":")[2]
        cache_engine = {"0001": "Memcached", "0002": "Redis", "Valkey": "Valkey"}.get(suffix, "")
    _put(attributes, "cache_engine", cache_engine)
    if "Snapshot" in base:
        return "Storage Snapshot", None
    type_text = instance_type.strip()
    if not type_text:
        marker = "NodeUsage:"
        if marker in base:
            type_text = base.split(marker, 1)[1]
    fam_code, size = _split_type(type_text)
    _put(attributes, "instance_type_family", fam_code)
    info = _CACHE_FAMILIES.get(fam_code)
    if info is None:
        return "Cache Instance", None
    _put(attributes, "current_generation", info[0])
    _put(attributes, "vcpu", _vcpu_for(fam_code, size) or "")
    return "Cache Instance", info[1]


def _apply_opensearch(
    attributes: dict[str, str],
    base: str,
    instance_type: str,
) -> tuple[str | None, str | None]:
    """Resolve an AmazonES row into (product_family, instance_family)."""
    if base.startswith("ES:"):
        media = ""
        if base.startswith("ES:GP3-PIOPS"):
            media = "GP3-PIOPS-Storage"
        elif base.startswith("ES:GP3-Provisioned-ThroughPut"):
            media = "GP3-ThroughPut-Storage"
        elif base.startswith("ES:GP3-Storage"):
            media = "GP3"
        elif base.startswith("ES:GP2-Storage"):
            media = "GP2"
        elif base.startswith("ES:PIOPS-Storage"):
            media = "PIOPS-Storage"
        elif base.startswith("ES:Magnetic-Storage"):
            media = "Magnetic"
        elif base.startswith("ES:Managed-Storage"):
            media = "Managed-Storage"
        _put(attributes, "storage_media", media)
        return "Amazon OpenSearch Service Volume", None

    type_text = instance_type.strip()
    if not type_text:
        for marker in ("ESInstance:", "EnhancedOSExtendedSupport:"):
            if base.startswith(marker):
                type_text = base[len(marker) :]
                break
    fam_code, size = _split_type(type_text)
    _put(attributes, "instance_type_family", fam_code)
    record = _ES_SPECIAL_FAMILIES.get(fam_code) or _EC2_FAMILIES.get(fam_code)
    if record is None:
        return "Amazon OpenSearch Service Instance", None
    _put(
        attributes, "current_generation", _ES_GENERATION_OVERRIDES.get(fam_code, record.generation)
    )
    _put(attributes, "vcpu", _vcpu_for(fam_code, size) or "")
    if fam_code not in _ES_MEMORY_OMIT_FAMILIES:
        _put(attributes, "memory", _memory_from_unit(record.memory_per_unit, size))
    ec2_record = _EC2_FAMILIES.get(fam_code)
    if ec2_record is not None and ec2_record.storage:
        storage = "EBS Only" if ec2_record.storage == "EBS only" else ec2_record.storage
        _put(attributes, "storage", storage)
    return "Amazon OpenSearch Service Instance", record.family


#: SageMaker families whose price list rows all carry a GPU count. Rows of the others
#: say ``N/A`` or leave it out for some uses, so they get no ``gpu`` key.
_SAGEMAKER_GPU_FAMILIES: Final[frozenset[str]] = frozenset({"g5", "g6", "p4d", "p5"})


def _apply_sagemaker(attributes: dict[str, str], base: str) -> str:
    """Resolve an AmazonSageMaker instance row; return its product_family.

    SageMaker instances have the EC2 instance's vCPUs and memory. AWS's price list
    gives them no instance family.
    """
    fam_code, size = _split_type(base.partition(":ml.")[2])
    _put(attributes, "current_generation", "Yes")
    _put(attributes, "vcpu", _vcpu_for(fam_code, size) or "")
    record = _EC2_FAMILIES.get(fam_code)
    if record is not None:
        _put(attributes, "memory", _memory_from_unit(record.memory_per_unit, size))
    if fam_code in _SAGEMAKER_GPU_FAMILIES:
        _put(attributes, "gpu", _EC2_GPU_COUNTS.get(fam_code, {}).get(size, ""))
    return "ML Instance"


def _apply_redshift(
    attributes: dict[str, str],
    base: str,
    instance_type: str,
) -> tuple[str | None, str | None]:
    """Resolve an AmazonRedshift row into (product_family, instance_family)."""
    lower = base.lower()
    if "snapshot" in lower:
        _put(attributes, "storage_media", "Amazon S3")
        return "Storage Snapshot", None
    if base.startswith("RMS:") or "managed storage" in lower:
        _put(attributes, "storage_media", "Amazon S3")
        return "Redshift Managed Storage", None
    if base.startswith("CS"):
        return "Redshift Concurrency Scaling", None
    if "serverless" in lower:
        return "Serverless", None
    type_text = instance_type.strip()
    if not type_text and base.startswith("Node:"):
        type_text = base[len("Node:") :]
    fam_code, size = _split_type(type_text)
    _put(attributes, "instance_type_family", fam_code)
    family = "Compute Instance" if (base.startswith("Node") or type_text) else None
    if fam_code not in _REDSHIFT_FAMILIES:
        return family, None
    _put(attributes, "current_generation", "Yes")
    if fam_code == "ra3":
        vcpu = _REDSHIFT_RA3_VCPU.get(size, "")
    else:
        vcpu = _vcpu_for(fam_code, size) or ""
    _put(attributes, "vcpu", vcpu)
    if vcpu and fam_code in ("ra3", "rg"):
        _put(attributes, "memory", f"{int(vcpu) * 8} GiB")
    return family, None


def _apply_dynamodb(
    attributes: dict[str, str],
    base: str,
    operation: str,
    billing_mode: str,
) -> str | None:
    """Resolve an AmazonDynamoDB row into its product family."""
    if base.startswith(("TimedStorage", "IA-TimedStorage")):
        volume_type = "Amazon DynamoDB - Indexed DataStore"
        if base.startswith("IA-"):
            volume_type += " - IA"
        _put(attributes, "volume_type", volume_type)
        return "Database Storage"
    ia = base.startswith("IA-")
    core = base[3:] if ia else base
    rows: dict[str, tuple[str, str, str]] = {
        "ReadCapacityUnit-Hrs": (
            "Provisioned IOPS",
            "DDB-ReadUnits",
            "DynamoDB Provisioned Read Units",
        ),
        "WriteCapacityUnit-Hrs": (
            "Provisioned IOPS",
            "DDB-WriteUnits",
            "DynamoDB Provisioned Write Units",
        ),
        "ReplWriteCapacityUnit-Hrs": (
            "Provisioned IOPS",
            "DDB-ReplicatedWriteUnits",
            "DynamoDB Provisioned Replicated Write Units",
        ),
        "ReadRequestUnits": (
            "Amazon DynamoDB PayPerRequest Throughput",
            "DDB-ReadUnits",
            "DynamoDB PayPerRequest Read Request Units",
        ),
        "WriteRequestUnits": (
            "Amazon DynamoDB PayPerRequest Throughput",
            "DDB-WriteUnits",
            "DynamoDB PayPerRequest Write Request Units",
        ),
        "ReplWriteRequestUnits": (
            "Amazon DynamoDB PayPerRequest Throughput",
            "DDB-ReplicatedWriteUnits",
            "DynamoDB PayPerRequest Replicated Write Request Units",
        ),
    }
    # A reserved capacity fee is priced under the meter it reserves.
    core = {
        "HeavyUsage:dynamodb.read": "ReadCapacityUnit-Hrs",
        "HeavyUsage:dynamodb.write": "WriteCapacityUnit-Hrs",
    }.get(core, core)
    spec = rows.get(core)
    if spec is not None:
        family, group, description = spec
        if ia and core.startswith("Repl") and "Capacity" in core:
            family = "DDB-Operation-ReplicatedWrite"
        if ia:
            group += "IA"
            description += " IA"
        _put(attributes, "group", group)
        _put(attributes, "group_description", description)
        return family
    op = operation.strip()
    if op == "CommittedThroughput":
        return "Provisioned IOPS"
    if op == "PayPerRequestThroughput":
        return "Amazon DynamoDB PayPerRequest Throughput"
    if op == "StandardStorage":
        return "Database Storage"
    mode = billing_mode.strip().upper()
    if mode == "PAY_PER_REQUEST":
        return "Amazon DynamoDB PayPerRequest Throughput"
    if mode == "PROVISIONED":
        return "Provisioned IOPS"
    return None


def _apply_s3(
    attributes: dict[str, str],
    base: str,
    operation: str,
    volume_type: str,
) -> str | None:
    """Resolve an AmazonS3 row into its product family."""
    if base in _S3_FEES:
        return _S3_FEES[base][0]
    if base in _S3_RETRIEVALS:
        group, description = _S3_RETRIEVALS[base]
        _put(attributes, "group", group)
        _put(attributes, "group_description", description)
        return "API Request"
    if operation in _S3_TRANSITION_TARGETS:
        _put(attributes, "group", f"S3-API-{base.removeprefix('Requests-')}")
        _put(
            attributes,
            "group_description",
            f"Lifecycle Transition Requests into {_S3_TRANSITION_TARGETS[operation]}",
        )
        return None
    if _is_data_transfer(base):
        _put(attributes, "transfer_type", _transfer_type(base))
        return "Data Transfer"
    if base.startswith("Requests-"):
        if base == "Requests-Tier1":
            _put(attributes, "group", "S3-API-Tier1")
            _put(attributes, "group_description", "PUT/COPY/POST or LIST requests")
        elif base == "Requests-Tier2":
            _put(attributes, "group", "S3-API-Tier2")
            _put(attributes, "group_description", "GET and all other requests")
        return "API Request"
    key = _S3_STORAGE_CLASS_CODES.get(volume_type.strip().upper(), base)
    if key not in _S3_STORAGE or base.startswith("TimedStorage-INT-"):
        # Only the usage type names an Intelligent-Tiering access tier.
        key = base if base in _S3_STORAGE else ""
    if key in _S3_STORAGE:
        storage_class, cur_volume_type, availability, durability = _S3_STORAGE[key]
        _put(attributes, "storage_class", storage_class)
        _put(attributes, "volume_type", cur_volume_type)
        _put(attributes, "availability", availability)
        _put(attributes, "durability", durability)
        return "Storage"
    if base.startswith("TimedStorage"):
        return "Storage"
    return None


#: CloudWatch usage type to its product family, group and group description.
_CLOUDWATCH_MONITORING: Final[dict[str, tuple[str, str, str]]] = {
    "CW:MetricMonitorUsage": ("Metric", "Metric", "CloudWatch Custom Metrics"),
    "CW:AlarmMonitorUsage": ("Alarm", "Alarm", "CloudWatch Alarms"),
    "CW:HighResAlarmMonitorUsage": ("Alarm", "Alarm", "CloudWatch Alarms"),
    "CW:CompositeAlarmMonitorUsage": ("Alarm", "Alarm", "CloudWatch Alarms"),
    "CW:Requests": ("API Request", "CW-Requests", "CloudWatch API Requests"),
    "CW:GMD-Metrics": ("API Request", "CW-Requests", "CloudWatch Bulk API Requests"),
}

#: CloudWatch alarm usage type to the kind of alarm the price list names.
_CLOUDWATCH_ALARM_TYPES: Final[dict[str, str]] = {
    "CW:AlarmMonitorUsage": "Standard",
    "CW:HighResAlarmMonitorUsage": "High Resolution",
    "CW:CompositeAlarmMonitorUsage": "Composite",
}


def _apply_cloudwatch(attributes: dict[str, str], base: str, raw_usage: str) -> str | None:
    """Resolve an AmazonCloudWatch row into its product family."""
    if base.startswith("DataProcessing-Bytes"):
        _put(attributes, "group", "Ingested Logs")
        _put(attributes, "group_description", "Existing system, application, and custom log files")
        return "Data Payload"
    if base.startswith("DataScanned-Bytes"):
        _put(attributes, "group", "Queried Logs")
        _put(attributes, "group_description", "Log data queried using CloudWatch Logs Insights")
        return "Data Payload"
    if base.startswith("TimedStorage-ByteHrs"):
        _put(attributes, "storage_media", "Amazon S3")
        current = raw_usage != base
        if current:
            _put(attributes, "group", "Amazon CloudWatch Standard Storage pricing current")
            _put(attributes, "group_description", "Amazon CloudWatch Logs Storage Current version")
        else:
            _put(attributes, "group", "Amazon CloudWatch Standard Storage pricing legacy")
            _put(attributes, "group_description", "Amazon CloudWatch Logs Storage Legacy version")
        return "Storage Snapshot"
    if base.startswith("DashboardsUsageHour"):
        _put(attributes, "group", "Dashboard")
        _put(attributes, "group_description", "CloudWatch Dashboards")
        return "Dashboard"
    product_family, group, description = _CLOUDWATCH_MONITORING.get(base, (None, "", ""))
    _put(attributes, "group", group)
    _put(attributes, "group_description", description)
    _put(attributes, "alarm_type", _CLOUDWATCH_ALARM_TYPES.get(base, ""))
    return product_family


def _apply_kms(attributes: dict[str, str], base: str) -> str | None:
    """Resolve an awskms row into its product family."""
    if base.startswith("KMS-Keys"):
        return "Encryption Key"
    if base.startswith("KMS-Requests"):
        group = "awskms-APIRequest-All"
        description = "All AWS KMS API requests"
        if base == "KMS-Requests-Asymmetric":
            group = "awskms-Requests-Asymmetric"
            description = "AWS KMS Asymmetric Requests except RSA_2048API"
        elif base != "KMS-Requests":
            suffix = base[len("KMS-Requests-") :]
            group = f"awskms-Requests-{suffix}"
            description = f"AWS KMS API Requests {suffix}"
        _put(attributes, "group", group)
        _put(attributes, "group_description", description)
        return "API Request"
    return None


def _apply_sns(attributes: dict[str, str], base: str) -> str | None:
    """Resolve an AmazonSNS row into its product family."""
    if base == "Requests-Tier1":
        _put(attributes, "group", "SNS-Requests-Tier1")
        _put(attributes, "group_description", "Amazon SNS API Requests")
        return "API Request"
    if base.startswith("F-Request"):
        _put(attributes, "group", "SNS-FIFO-Requests")
        _put(attributes, "group_description", "Amazon SNS FIFO API Requests")
        return "API Request"
    return None


def _apply_apigateway(base: str, operation: str) -> str | None:
    """Resolve an AmazonApiGateway row into its product family."""
    if "WebSocket" in operation or base.startswith(("ApiGatewayMessage", "ApiGatewayMinute")):
        return "WebSocket"
    if base.startswith(("ApiGatewayRequest", "ApiGatewayHttpRequest")) or operation in {
        "ApiGatewayRequest",
        "ApiGatewayHttpApi",
    }:
        return "API Calls"
    return None


#: Amazon VPC usage type to (product family, group, group description). AWS's offer leaves the
#: family blank for public IPv4 addresses and Transit Gateway.
_VPC_PRODUCTS: Final[dict[str, tuple[str | None, str, str]]] = {
    "PublicIPv4:InUseAddress": (
        None,
        "VPCPublicIPv4Address",
        "Hourly charge for In-use Public IPv4 Addresses",
    ),
    "PublicIPv4:IdleAddress": (
        None,
        "VPCPublicIPv4Address",
        "Hourly charge for Idle Public IPv4 Addresses",
    ),
    "VpcEndpoint-Hours": ("VpcEndpoint", "VPCE:VpcEndpoint", "Hourly charge for VPC Endpoints"),
    "VpcEndpoint-Bytes": (
        "VpcEndpoint",
        "VPCE:VpcEndpoint",
        "Charge for per GB data processed by VPC Endpoints",
    ),
    "TransitGateway-Hours": (
        None,
        "AWSTransitGateway",
        "Hourly charge for Transit Gateway VPC Attachments",
    ),
    "TransitGateway-Bytes": (
        None,
        "AWSTransitGateway",
        "Charge for per GB data processed by AWS Transit Gateways for VPC attachments",
    ),
}


def _apply_vpc(attributes: dict[str, str], base: str) -> str | None:
    """Resolve an AmazonVPC row into its product family."""
    product_family, group, description = _VPC_PRODUCTS.get(base, (None, "", ""))
    _put(attributes, "group", group)
    _put(attributes, "group_description", description)
    return product_family


def _apply_cloudfront(attributes: dict[str, str], base: str) -> str | None:
    """Resolve an AmazonCloudFront row into its product family."""
    if base.startswith("Requests") or "Requests-" in base:
        return "Request"
    if base.startswith("DataTransfer") or "DataTransfer-" in base or "-Out-Bytes" in base:
        if base == "DataTransfer-Out-Bytes":
            _put(attributes, "transfer_type", "CloudFront Outbound")
        return "Data Transfer"
    if base.startswith("Lambda-Edge"):
        return "Serverless"
    return None


@functools.lru_cache(maxsize=None)  # noqa: UP033
def product_attributes(
    *,
    product_code: str,
    usage_type: str,
    operation: str,
    region: str,
    instance_type: str = "",
    volume_type: str = "",
    billing_mode: str = "",
    lb_type: str = "",
    memory_size: str = "",
    operating_system: str = "",
    tenancy: str = "",
    engine: str = "",
    multi_az: bool = False,
    product_name: str = "",
) -> ProductAttributes:
    """Resolve CUR 2.0 product columns and the ``product`` map for one row.

    Usage type and operation determine service-specific values wherever AWS
    encodes them there (RDS engine from ``CreateDBInstance:NNNN``, Multi-AZ
    from ``Multi-AZUsage:``, EC2 OS from ``RunInstances:NNNN``, cache engine
    from ``CreateCacheCluster:NNNN``); the optional arguments override or
    supply values not encoded in those strings.

    Args:
        product_code: CUR ``line_item_product_code``, e.g. ``"AmazonEC2"``.
        usage_type: ``line_item_usage_type`` (may carry a region prefix).
        operation: ``line_item_operation``.
        region: AWS region code, e.g. ``"us-east-1"``. Ignored for CloudFront, whose
            location comes from the usage type's edge geography.
        instance_type: Instance type/class when the usage row has one.
        volume_type: EBS/RDS/S3 storage type when known.
        billing_mode: Caller's billing mode (DynamoDB/ECS) fallback.
        lb_type: Load balancer type (``application``, ``network``, ...).
        memory_size: Caller's memory size; accepted for API compatibility (no
            AWS product attribute is populated from it here).
        operating_system: EC2 operating system override.
        tenancy: EC2 tenancy override.
        engine: RDS/ElastiCache engine override.
        multi_az: Force RDS Multi-AZ when true.
        product_name: Listing title for Marketplace rows (or support-row
            label); overrides the mapped AWS service name.

    Returns:
        The frozen :class:`ProductAttributes` result.
    """
    _ = memory_size
    code = product_code.strip()
    raw_usage = usage_type.strip()
    base = _strip_usage_prefix(raw_usage)
    op = operation.strip()
    if code == CLOUDFRONT_PRODUCT_CODE:
        region = ""

    attributes: dict[str, str] = {}
    _put(attributes, "region", region)

    service_name = product_name.strip() or _SERVICE_NAMES.get(code, "")
    servicecode = code
    if code in ("AmazonEC2", "AmazonS3") and _is_data_transfer(base):
        servicecode = "AWSDataTransfer"
    _put(attributes, "product_name", service_name)
    _put(attributes, "servicename", _SERVICE_NAMES.get(servicecode, ""))

    product_family: str | None = None
    instance_family: str | None = None

    if code == "AmazonEC2":
        product_family, instance_family = _apply_ec2(
            attributes, base, op, instance_type, volume_type, operating_system, tenancy
        )
    elif code == "AWSELB":
        product_family = _apply_elb(attributes, base, op, lb_type)
    elif code == "AWSLambda":
        product_family = "Serverless"
        if base == "Request":
            _put(attributes, "group", "AWS-Lambda-Requests")
            _put(attributes, "group_description", "Invocation call for a Lambda function")
        elif base == "Lambda-GB-Second":
            _put(attributes, "group", "AWS-Lambda-Duration")
            _put(
                attributes,
                "group_description",
                "Invocation duration weighted by memory assigned to function, measured in GB-s",
            )
    elif code == "AmazonDynamoDB":
        product_family = _apply_dynamodb(attributes, base, op, billing_mode)
    elif code in ("AmazonEKS", "AmazonECS"):
        product_family = "Compute"
        if code == "AmazonECS":
            if tenancy:
                _put(attributes, "tenancy", tenancy)
            elif "Fargate" in base or op == "FargateTask":
                _put(attributes, "tenancy", "Shared")
            os_override = operating_system or ("Windows" if "Windows" in raw_usage else "")
            _put(attributes, "operating_system", os_override)
    elif code == "AmazonElastiCache":
        product_family, instance_family = _apply_elasticache(
            attributes, base, op, instance_type, engine
        )
    elif code == "AmazonRedshift":
        product_family, instance_family = _apply_redshift(attributes, base, instance_type)
    elif code == "AmazonES":
        product_family, instance_family = _apply_opensearch(attributes, base, instance_type)
    elif code == "AmazonRDS":
        product_family, instance_family = _apply_rds(
            attributes, base, op, instance_type, volume_type, engine, multi_az
        )
    elif code == "AmazonS3":
        product_family = _apply_s3(attributes, base, op, volume_type)
    elif code == "AWSQueueService":
        if base.startswith("Requests") or op == "SendMessage":
            product_family = "API Request"
            _put(attributes, "group", "SQS-APIRequest-Tier1")
            _put(attributes, "group_description", "Amazon SQS Requests")
    elif code == "AmazonSNS":
        product_family = _apply_sns(attributes, base)
    elif code == "AmazonCloudFront":
        product_family = _apply_cloudfront(attributes, base)
    elif code == "AmazonCloudWatch":
        product_family = _apply_cloudwatch(attributes, base, raw_usage)
    elif code == "awskms":
        product_family = _apply_kms(attributes, base)
    elif code == "AmazonApiGateway":
        product_family = _apply_apigateway(base, op)
    elif code == "AWSSecretsManager":
        if base.startswith("AWSSecretsManagerAPIRequest"):
            product_family = "API Request"
            _put(attributes, "group", "AWSSecretsManager-APIRequest")
        elif base.startswith("AWSSecretsManager-Secrets"):
            product_family = "Secret"
            _put(attributes, "group", "AWSSecretsManager-Secret")
    elif code == "AmazonBedrock":
        product_family = "Amazon Bedrock"
    elif code == "AmazonSageMaker":
        product_family = _apply_sagemaker(attributes, base)
    elif code == "AmazonAthena":
        product_family = "Athena Queries"
    elif code == "AWSGlue":
        product_family = "AWS Glue"
        _put(attributes, "group", _GLUE_GROUPS.get(base, ""))
    elif code == "AmazonVPC":
        product_family = _apply_vpc(attributes, base)
    elif code == "AWSDataTransfer" or (code not in _SERVICE_NAMES and not product_name.strip()):
        if _is_data_transfer(base):
            product_family = "Data Transfer"
            _put(attributes, "transfer_type", _transfer_type(base))
    elif code == "ComputeSavingsPlans":
        product_family = "Savings Plan"
        if region == SAVINGS_PLAN_GLOBAL_REGION:
            product_family = "ComputeSavingsPlans"
    elif code.startswith("AWSSupport"):
        product_family = "Support"

    # AWS leaves product_location/location_type blank on every data-transfer
    # row; product_from_*/product_to_* carry the two endpoints instead.
    location = _location_name(region) if region and servicecode != "AWSDataTransfer" else None
    if code == "ComputeSavingsPlans" and region == SAVINGS_PLAN_GLOBAL_REGION:
        location = SAVINGS_PLAN_GLOBAL_LOCATION
    if code == "AmazonCloudWatch" and not region:
        location = "Any"
    location_type = "AWS Region" if location is not None else None
    if code == CLOUDFRONT_PRODUCT_CODE and product_family != "Data Transfer":
        geography = edge_geography(code, raw_usage)
        if geography is not None:
            location, location_type = geography.name, EDGE_LOCATION_TYPE
    entries = tuple(
        sorted(
            (key, value) for key, value in attributes.items() if value and key in _ATTRIBUTE_KEYS
        )
    )
    _, fee_code, fee_description = _S3_FEES.get(base, _NO_FEE) if code == "AmazonS3" else _NO_FEE
    return ProductAttributes(
        product_family=product_family,
        servicecode=servicecode,
        location=location,
        location_type=location_type,
        instance_family=instance_family,
        attributes=entries,
        internet_egress=_internet_egress(code, raw_usage, base, region),
        fee_code=fee_code,
        fee_description=fee_description,
    )
