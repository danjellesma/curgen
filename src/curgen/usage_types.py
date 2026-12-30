"""AWS CUR 2.0 usage-type spelling.

AWS prefixes ``line_item_usage_type`` with a region code outside us-east-1
(``USW2-BoxUsage:m5.large``, ``EU-BoxUsage:m5.large``, ``APS1-NatGateway-Hours``)
and usually leaves us-east-1 unprefixed. Some services are different:

* API Gateway, Athena, Glue, Secrets Manager, EKS, Fargate, SageMaker and Amazon VPC prefix
  us-east-1 too (``USE1-...``).
* KMS uses the full region name for every region (``us-east-1-KMS-Keys``).
* Bedrock usage types already carry the exporter's prefix and must not be
  prefixed again.

CloudFront is priced by edge geography rather than region code: its usage types
carry the edge-geography prefix (``US-``, ``EU-``, ``JP-`` ...) for the geography
the region's CloudFront rates come from; see
``curgen.pricing._CLOUDFRONT_EDGE_PREFIX_BY_REGION``.

Data transfer between regions names both of them, billing region first
(``USE1-USE2-AWS-Out-Bytes``), and spells out us-east-1 as ``USE1``; see
:func:`inter_region_transfer`.

The prefix table was derived from the AWS Price List ``usagetype`` and
``regionCode`` pairs for the 36 standard regions in ``pricing/aws_pricing.json``.
Local Zones, Wavelength Zones and Outposts are not modeled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

#: Short region code used as the usage-type prefix, for the 36 standard regions.
#: us-east-1 is empty (AWS usually emits no prefix there).
REGION_PREFIX: dict[str, str] = {
    "af-south-1": "AFS1",
    "ap-east-1": "APE1",
    "ap-east-2": "APE2",
    "ap-northeast-1": "APN1",
    "ap-northeast-2": "APN2",
    "ap-northeast-3": "APN3",
    "ap-south-1": "APS3",
    "ap-south-2": "APS5",
    "ap-southeast-1": "APS1",
    "ap-southeast-2": "APS2",
    "ap-southeast-3": "APS4",
    "ap-southeast-4": "APS6",
    "ap-southeast-5": "APS7",
    "ap-southeast-6": "APS8",
    "ap-southeast-7": "APS9",
    "ca-central-1": "CAN1",
    "ca-west-1": "CAN2",
    "eu-central-1": "EUC1",
    "eu-central-2": "EUC2",
    "eu-north-1": "EUN1",
    "eu-south-1": "EUS1",
    "eu-south-2": "EUS2",
    "eu-west-1": "EU",
    "eu-west-2": "EUW2",
    "eu-west-3": "EUW3",
    "il-central-1": "ILC1",
    "me-central-1": "MEC1",
    "me-south-1": "MES1",
    "mx-central-1": "MXC1",
    "sa-east-1": "SAE1",
    "us-east-1": "",
    "us-east-2": "USE2",
    "us-gov-east-1": "UGE1",
    "us-gov-west-1": "UGW1",
    "us-west-1": "USW1",
    "us-west-2": "USW2",
}


#: AWS CUR ``line_item_operation`` for an EC2 instance hour, per operating system.
EC2_OPERATION_BY_OS: dict[str, str] = {
    "Linux": "RunInstances",
    "Windows": "RunInstances:0002",
    "RHEL": "RunInstances:0010",
    "SUSE": "RunInstances:000g",
}


def ec2_operation(
    operating_system: str,
    *,
    spot: bool = False,
    availability_zone: str | None = None,
) -> str:
    """Return the CUR operation code for an EC2 instance hour.

    AWS documents Spot operations with a ``:SVnnn`` suffix derived from the
    Availability Zone, e.g. ``RunInstances:0010:SV006`` for RHEL Spot in
    ``us-east-1f`` (AWS's worked example calls that Zone 6). The number is
    approximate: it maps the trailing zone letter to its alphabetical position
    (``a`` = 1, ``f`` = 6), not AWS's account-specific physical zone mapping.

    Args:
        operating_system: EC2 operating system (Linux, Windows, RHEL, SUSE).
        spot: Whether this is Spot usage.
        availability_zone: The instance's Availability Zone, used only for Spot.

    Returns:
        ``RunInstances`` (or the platform-suffixed code), plus ``:SVnnn`` for
        Spot.
    """
    operation = EC2_OPERATION_BY_OS.get(operating_system, "RunInstances")
    if not spot:
        return operation
    letter = (availability_zone or "a")[-1:].lower()
    zone_number = ord(letter) - ord("a") + 1 if letter.isalpha() else 1
    return f"{operation}:SV{zone_number:03d}"


#: Usage-type prefix of the $0 row for everything a capacity reservation holds.
RESERVATION_USAGE = "Reservation:"

#: Usage-type prefix of the instance hours a capacity reservation holds and nothing uses.
UNUSED_RESERVATION_USAGE = "UnusedBox:"


def regional(base: str, region: str) -> str:
    """Prefix ``base`` with the region's short code, except in us-east-1.

    Args:
        base: The AWS usage-type base name, e.g. ``BoxUsage:m5.large``.
        region: An AWS region code.

    Returns:
        ``USW2-BoxUsage:m5.large`` outside us-east-1, or ``base`` in us-east-1.
    """
    if region == "us-east-1":
        return base
    prefix = REGION_PREFIX.get(region, "")
    return f"{prefix}-{base}" if prefix else base


def always_short(base: str, region: str) -> str:
    """Prefix ``base`` with the short region code, including ``USE1`` in us-east-1.

    Used by API Gateway, Athena, Glue, Secrets Manager, EKS, Fargate, SageMaker and Amazon
    VPC, whose us-east-1 price-list usage types carry the ``USE1-`` prefix.

    Args:
        base: The AWS usage-type base name, e.g. ``ApiGatewayRequest``.
        region: An AWS region code.

    Returns:
        ``USE1-ApiGatewayRequest`` in us-east-1, ``EU-...`` in eu-west-1.
    """
    prefix = "USE1" if region == "us-east-1" else REGION_PREFIX.get(region, "")
    return f"{prefix}-{base}" if prefix else base


def inter_region_transfer(region: str, other_region: str, *, outbound: bool) -> str:
    """Name one side of a data transfer between two regions.

    AWS puts the region being billed first on both sides, so traffic from
    us-east-2 to ap-south-1 is ``USE2-APS3-AWS-Out-Bytes`` in us-east-2 and
    ``APS3-USE2-AWS-In-Bytes`` in ap-south-1.

    Args:
        region: The region this side bills in.
        other_region: The region at the other end.
        outbound: Whether ``region`` sends the traffic.

    Returns:
        The usage type, e.g. ``USE1-EU-AWS-Out-Bytes``.
    """
    direction = "Out" if outbound else "In"
    return always_short(always_short(f"AWS-{direction}-Bytes", other_region), region)


def inter_region_transfer_type(*, outbound: bool) -> str:
    """Return AWS's ``transferType`` for one side of an inter-region transfer."""
    return "InterRegion Outbound" if outbound else "InterRegion Inbound"


def region_name(base: str, region: str) -> str:
    """Prefix ``base`` with the full region name, as KMS usage types do.

    Args:
        base: The AWS usage-type base name, e.g. ``KMS-Keys``.
        region: An AWS region code.

    Returns:
        ``us-east-1-KMS-Keys``, ``eu-west-1-KMS-Keys``.
    """
    return f"{region}-{base}"


#: S3 usage-type base name and ``storageClass`` product attribute per CURGen
#: storage class. AWS names a base per class (``TimedStorage-SIA-ByteHrs``), and
#: also exposes the class as the ``storageClass`` product attribute. The values
#: come from the AmazonS3 offer's ``TimedStorage-*ByteHrs`` products. The offer
#: has no priced Glacier Deep Archive storage row (only ``TimedStorage-GDA-Staging``),
#: so ``DEEP_ARCHIVE`` uses the name AWS's CUR emits for it.
S3_STORAGE_USAGE: dict[str, tuple[str, str]] = {
    "STANDARD": ("TimedStorage-ByteHrs", "General Purpose"),
    "STANDARD_IA": ("TimedStorage-SIA-ByteHrs", "Infrequent Access"),
    "ONEZONE_IA": ("TimedStorage-ZIA-ByteHrs", "Infrequent Access"),
    "GLACIER": ("TimedStorage-GlacierByteHrs", "Archive"),
    "GLACIER_IR": ("TimedStorage-GIR-ByteHrs", "Archive Instant Retrieval"),
    "DEEP_ARCHIVE": ("TimedStorage-GDA-ByteHrs", "Archive"),
    "INTELLIGENT_TIERING": ("TimedStorage-INT-FA-ByteHrs", "Intelligent-Tiering"),
}

#: Usage-type base name and operation per Intelligent-Tiering access
#: tier below Frequent Access. The offer leaves the operation blank. It names one in the
#: price descriptions of the two archive tiers; the others take the operation every S3
#: storage row has here.
S3_ACCESS_TIER_USAGE: dict[str, tuple[str, str]] = {
    "infrequent": ("TimedStorage-INT-IA-ByteHrs", "StandardStorage"),
    "archive_instant": ("TimedStorage-INT-AIA-ByteHrs", "StandardStorage"),
    "archive": ("TimedStorage-INT-AA-ByteHrs", "IntelligentTieringAAStorage"),
    "deep_archive": ("TimedStorage-INT-DAA-ByteHrs", "IntelligentTieringDAAStorage"),
}

#: Retrieval usage type per storage class with one retrieval speed.
S3_RETRIEVAL_USAGE: dict[str, str] = {
    "STANDARD_IA": "Retrieval-SIA",
    "ONEZONE_IA": "Retrieval-ZIA",
    "GLACIER_IR": "Retrieval-GIR",
}

#: Early-delete usage type per storage class with a minimum storage duration.
S3_EARLY_DELETE_USAGE: dict[str, str] = {
    "STANDARD_IA": "EarlyDelete-SIA",
    "ONEZONE_IA": "EarlyDelete-ZIA",
    "GLACIER_IR": "EarlyDelete-GIR",
    "GLACIER": "EarlyDelete-ByteHrs",
}

#: Lifecycle transition usage type and operation per class objects move into.
S3_TRANSITION_USAGE: dict[str, tuple[str, str]] = {
    "STANDARD_IA": ("Requests-Tier4", "S3-SIATransition"),
    "ONEZONE_IA": ("Requests-Tier4", "S3-ZIATransition"),
    "INTELLIGENT_TIERING": ("Requests-Tier4", "S3-INTTransition"),
    "GLACIER_IR": ("Requests-Tier4", "S3-GIRTransition"),
    "GLACIER": ("Requests-Tier3", "S3-GlacierTransition"),
    "DEEP_ARCHIVE": ("Requests-Tier3", "S3-GDATransition"),
}

#: EBS volume types whose usage-type suffix differs from the volume type name.
_EBS_SUFFIX: dict[str, str] = {"io1": "piops"}

#: RDS instance-class families whose usage type keeps the full ``xlarge`` size.
_RDS_FULL_XLARGE_FAMILIES: frozenset[str] = frozenset(
    {"m1", "m2", "m3", "m4", "r3", "r4", "t2", "t4g", "x2g"}
)

#: RDS instance classes whose usage type keeps the full ``xlarge`` size.
_RDS_FULL_XLARGE_CLASSES: frozenset[str] = frozenset({"db.x1e.xlarge"})

#: RDS instance-hour operation per engine, as AWS labels the engine in the offer.
_RDS_INSTANCE_OPERATIONS: dict[str, str] = {
    "mysql": "CreateDBInstance:0002",
    "postgres": "CreateDBInstance:0014",
    "mariadb": "CreateDBInstance:0018",
    "aurora-mysql": "CreateDBInstance:0016",
    "aurora-postgresql": "CreateDBInstance:0021",
    "sqlserver-ex": "CreateDBInstance:0010",
    "sqlserver-web": "CreateDBInstance:0011",
    "sqlserver-se": "CreateDBInstance:0012",
    "sqlserver-ee": "CreateDBInstance:0015",
    "oracle-se2": "CreateDBInstance:0020",
    "oracle-se2-byol": "CreateDBInstance:0019",
    "oracle-ee": "CreateDBInstance:0005",
    "db2-se": "CreateDBInstance:0028",
    "db2-ae": "CreateDBInstance:0029",
}

#: RDS instance-hour operation AWS writes when no engine has a published code.
_RDS_BARE_OPERATION = "CreateDBInstance"


def rds_instance_class(db_instance_class: str) -> str:
    """Return AWS's RDS usage-type spelling of a DB instance class.

    AWS shortens the ``xlarge`` suffix to ``xl`` in RDS usage types
    (``InstanceUsage:db.r6g.2xl``) except for the legacy families and classes
    that keep the full size name.

    Args:
        db_instance_class: The DB instance class, e.g. ``db.r6g.2xlarge``.

    Returns:
        The class as the usage type spells it, e.g. ``db.r6g.2xl``.
    """
    if db_instance_class in _RDS_FULL_XLARGE_CLASSES:
        return db_instance_class
    if not db_instance_class.endswith("xlarge"):
        return db_instance_class
    family = db_instance_class.rpartition(".")[0].rpartition(".")[2]
    if family in _RDS_FULL_XLARGE_FAMILIES:
        return db_instance_class
    return f"{db_instance_class[: -len('xlarge')]}xl"


def rds_operation(engine: str) -> str:
    """Return the CUR operation code for an RDS instance hour.

    Args:
        engine: Database engine, e.g. ``mysql`` or ``postgres``.

    Returns:
        ``CreateDBInstance:NNNN`` for a known engine, or bare
        ``CreateDBInstance`` for an unknown one.
    """
    return _RDS_INSTANCE_OPERATIONS.get(engine, _RDS_BARE_OPERATION)


def elasticache_operation(engine: str) -> str:
    """Return the CUR operation code for an ElastiCache node hour."""
    return {
        "memcached": "CreateCacheCluster:0001",
        "redis": "CreateCacheCluster:0002",
        "valkey": "CreateCacheCluster:Valkey",
    }.get(engine, "CreateCacheCluster")


def reservation_operation(service: str, operating_system: str, engine: str) -> str:
    """Return the CUR operation of the usage a Reserved Instance covers.

    Args:
        service: The reservation's CURGen service code.
        operating_system: The EC2 operating system; ignored for other services.
        engine: The database or cache engine; ignored for other services.

    Returns:
        The covered usage's operation, or ``""`` for an unknown service.
    """
    if service == "ec2":
        return EC2_OPERATION_BY_OS.get(operating_system, "RunInstances")
    if service == "rds":
        return rds_operation(engine)
    if service == "elasticache":
        return elasticache_operation(engine)
    if service == "opensearch":
        return "ESDomain"
    if service == "redshift":
        return "RunComputeNode:0001"
    if service == "dynamodb":
        return "CommittedThroughput"
    return ""


def ebs_operation(volume_type: str) -> str:
    """Return the CUR operation code for an EBS volume row.

    Standard/magnetic is the bare ``CreateVolume``; every other volume type
    appends its name, e.g. ``CreateVolume-Gp3``.
    """
    suffix = {
        "gp2": "Gp2",
        "gp3": "Gp3",
        "io1": "Io1",
        "io2": "Io2",
        "st1": "St1",
        "sc1": "Sc1",
    }.get(volume_type)
    return f"CreateVolume-{suffix}" if suffix else "CreateVolume"


def elb_operation(lb_type: str) -> str:
    """Return the CUR operation code for an Elastic Load Balancer row."""
    return {
        "application": "LoadBalancing:Application",
        "network": "LoadBalancing:Network",
        "gateway": "LoadBalancing:Gateway",
        "classic": "LoadBalancing",
    }.get(lb_type, "LoadBalancing")


#: Usage-type prefix AWS uses for a single-AZ RDS instance hour.
_RDS_INSTANCE_SINGLE_AZ = "InstanceUsage:"

#: Usage-type prefix AWS uses for a Multi-AZ RDS instance hour.
_RDS_INSTANCE_MULTI_AZ = "Multi-AZUsage:"

#: Both RDS instance-hour prefixes, in single-AZ then Multi-AZ order.
#:
#: AWS spells the two deployment options differently, but a Reserved Instance
#: covers either, so the commitment engine accepts every prefix here.
RDS_INSTANCE_USAGE_PREFIXES: tuple[str, ...] = (
    _RDS_INSTANCE_SINGLE_AZ,
    _RDS_INSTANCE_MULTI_AZ,
)

#: RDS storage and provisioned-IOPS usage types per storage type, single-AZ.
_RDS_STORAGE: dict[str, str] = {
    "gp2": "RDS:GP2-Storage",
    "gp3": "RDS:GP3-Storage",
    "io1": "RDS:PIOPS-Storage",
    "io2": "RDS:PIOPS-Storage-IO2",
}
_RDS_IOPS: dict[str, str] = {
    "gp3": "RDS:GP3-PIOPS",
    "io1": "RDS:PIOPS",
    "io2": "RDS:IO2-PIOPS",
}

#: RDS storage and provisioned-IOPS usage types per storage type, Multi-AZ.
#: gp2 bills no IOPS usage type in either deployment option.
_RDS_MULTI_AZ_STORAGE: dict[str, str] = {
    "gp2": "RDS:Multi-AZ-GP2-Storage",
    "gp3": "RDS:Multi-AZ-GP3-Storage",
    "io1": "RDS:Multi-AZ-PIOPS-Storage",
    "io2": "RDS:Multi-AZ-PIOPS-Storage-IO2",
}
_RDS_MULTI_AZ_IOPS: dict[str, str] = {
    "gp3": "RDS:Multi-AZ-GP3-PIOPS",
    "io1": "RDS:Multi-AZ-PIOPS",
    "io2": "RDS:Multi-AZ-IO2-PIOPS",
}

#: OpenSearch EBS storage usage types per volume type.
_ES_STORAGE: dict[str, str] = {
    "gp2": "ES:GP2-Storage",
    "gp3": "ES:GP3-Storage",
    "io1": "ES:PIOPS-Storage",
    "standard": "ES:Magnetic-Storage",
}


#: AWS's Savings Plan usage-type code per CURGen offering type.
_SAVINGS_PLAN_USAGE_CODES: dict[str, str] = {
    "ComputeSavingsPlans": "ComputeSP",
    "EC2InstanceSavingsPlans": "EC2SP",
}

#: Compact payment-option spelling used in Savings Plan usage types.
_SAVINGS_PLAN_PAYMENT_OPTIONS: dict[str, str] = {
    "No Upfront": "NoUpfront",
    "Partial Upfront": "PartialUpfront",
    "All Upfront": "AllUpfront",
}


def reservation_fee_usage_type(instance_type: str) -> str:
    """Return the usage type of a reservation's own fees, e.g. ``HeavyUsage:m5.large``."""
    return f"HeavyUsage:{instance_type}"


def savings_plan_usage_type(
    offering_type: str,
    term: str,
    payment_option: str,
    *,
    region: str = "",
    instance_type_family: str = "",
) -> str:
    """Return the CUR 2.0 usage type for a Savings Plan fee row.

    AWS's Savings Plans page spells a Compute plan ``ComputeSP:1yrPartialUpfront``
    and an EC2 Instance plan ``USE2-EC2SP:t3.1yrPartialUpfront``: Compute plans
    carry no region prefix, while EC2 Instance plans name the covered family and
    use the usual regional prefix (none in us-east-1).

    Args:
        offering_type: ``ComputeSavingsPlans`` or ``EC2InstanceSavingsPlans``.
        term: The plan term, ``1yr`` or ``3yr``.
        payment_option: ``No Upfront``, ``Partial Upfront`` or ``All Upfront``.
        region: The EC2 Instance plan's covered region (ignored for Compute plans).
        instance_type_family: The EC2 Instance plan's covered family.

    Returns:
        The Savings Plan fee usage type, e.g. ``ComputeSP:1yrNoUpfront`` or
        ``USE2-EC2SP:t3.1yrPartialUpfront``.
    """
    payment = _SAVINGS_PLAN_PAYMENT_OPTIONS.get(payment_option, payment_option.replace(" ", ""))
    code = _SAVINGS_PLAN_USAGE_CODES.get(offering_type, offering_type)
    if code == "EC2SP":
        return regional(f"EC2SP:{instance_type_family}.{term}{payment}", region)
    return f"{code}:{term}{payment}"


def s3_storage(storage_class: str, region: str) -> str:
    """Return the S3 storage usage type for a storage class.

    Args:
        storage_class: A CURGen S3 storage class, e.g. ``STANDARD_IA``.
        region: An AWS region code.

    Returns:
        ``TimedStorage-SIA-ByteHrs`` in us-east-1, ``EU-TimedStorage-SIA-ByteHrs``
        in eu-west-1. Unknown classes fall back to the Standard name.
    """
    base = S3_STORAGE_USAGE.get(storage_class, S3_STORAGE_USAGE["STANDARD"])[0]
    return regional(base, region)


def s3_storage_class_attribute(storage_class: str) -> str:
    """Return the ``storageClass`` product attribute for a CURGen storage class.

    Args:
        storage_class: A CURGen S3 storage class, e.g. ``GLACIER_IR``.

    Returns:
        AWS's attribute value (``Archive Instant Retrieval``), or ``""`` if the
        class is unknown.
    """
    return S3_STORAGE_USAGE.get(storage_class, ("", ""))[1]


def ebs_volume(volume_type: str, region: str) -> str:
    """Return the EBS storage usage type, e.g. ``EBS:VolumeUsage.piops`` for io1."""
    return regional(f"EBS:VolumeUsage.{_EBS_SUFFIX.get(volume_type, volume_type)}", region)


def ebs_iops(volume_type: str, region: str) -> str:
    """Return the EBS provisioned-IOPS usage type, e.g. ``EBS:VolumeP-IOPS.gp3``."""
    return regional(f"EBS:VolumeP-IOPS.{_EBS_SUFFIX.get(volume_type, volume_type)}", region)


def ebs_throughput(volume_type: str, region: str) -> str:
    """Return the EBS provisioned-throughput usage type, e.g. ``EBS:VolumeP-Throughput.gp3``."""
    return regional(f"EBS:VolumeP-Throughput.{_EBS_SUFFIX.get(volume_type, volume_type)}", region)


#: Usage type, CUR operation and unit of each EBS snapshot charge, by pricing component.
#:
#: The usage types and units are AWS's price list's. It leaves the operation blank on all
#: four, so the archive charges do too, and ``CreateSnapshot`` is an assumption.
EBS_SNAPSHOT_CHARGES: Final[dict[str, tuple[str, str, str]]] = {
    "standard": ("EBS:SnapshotUsage", "CreateSnapshot", "GB-Mo"),
    "archive": ("EBS:SnapshotArchiveStorage", "", "GB-Mo"),
    "retrieval": ("EBS:SnapshotArchiveRetrieval", "", "GB"),
    "early_delete": ("EBS:SnapshotArchiveEarlyDelete", "", "GB-Mo"),
}

#: Hours in the month that turns an early delete's unserved hours into GB-months. The
#: price list does not say, so this is an assumption: AWS's worked example uses 30 days
#: (https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-archive-pricing.html).
EBS_SNAPSHOT_EARLY_DELETE_MONTH_HOURS: Final = 720


def rds_instance(db_instance_class: str, *, multi_az: bool = False) -> str:
    """Return the RDS instance usage-type base name for a deployment option.

    AWS bills Multi-AZ instance hours under ``Multi-AZUsage:<class>`` and
    single-AZ hours under ``InstanceUsage:<class>``, spelling the class the
    way :func:`rds_instance_class` does. This returns the unprefixed base name
    because the interval ledger records base names; pass the result through
    :func:`regional` to render a line item.

    Args:
        db_instance_class: The DB instance class, e.g. ``db.m5.large``.
        multi_az: Whether the deployment is Multi-AZ.

    Returns:
        ``Multi-AZUsage:db.m5.xl`` or ``InstanceUsage:db.m5.xl``.
    """
    prefix = _RDS_INSTANCE_MULTI_AZ if multi_az else _RDS_INSTANCE_SINGLE_AZ
    return f"{prefix}{rds_instance_class(db_instance_class)}"


def rds_storage(storage_type: str, region: str, *, multi_az: bool = False) -> str:
    """Return the RDS storage usage type, e.g. ``RDS:PIOPS-Storage`` for io1.

    Args:
        storage_type: A CURGen RDS storage type, e.g. ``gp3``.
        region: An AWS region code.
        multi_az: Whether the deployment is Multi-AZ.

    Returns:
        The single-AZ or ``Multi-AZ`` spelling, region-prefixed outside
        us-east-1. Unknown types fall back to ``RDS:<TYPE>-Storage`` or
        ``RDS:Multi-AZ-<TYPE>-Storage``.
    """
    if multi_az:
        base = _RDS_MULTI_AZ_STORAGE.get(
            storage_type, f"RDS:Multi-AZ-{storage_type.upper()}-Storage"
        )
    else:
        base = _RDS_STORAGE.get(storage_type, f"RDS:{storage_type.upper()}-Storage")
    return regional(base, region)


def rds_iops(storage_type: str, region: str, *, multi_az: bool = False) -> str | None:
    """Return the RDS provisioned-IOPS usage type, or ``None`` if the type bills none.

    gp2 storage includes its IOPS in the per-GB rate, so AWS has no IOPS usage
    type in either deployment option. Unknown storage types likewise bill none,
    matching the single-AZ behaviour.

    Args:
        storage_type: A CURGen RDS storage type, e.g. ``io1``.
        region: An AWS region code.
        multi_az: Whether the deployment is Multi-AZ.

    Returns:
        The single-AZ or ``Multi-AZ`` spelling, region-prefixed outside
        us-east-1, or ``None`` when the storage type bills no IOPS.
    """
    table = _RDS_MULTI_AZ_IOPS if multi_az else _RDS_IOPS
    base = table.get(storage_type)
    return regional(base, region) if base else None


#: Usage-type prefix of an Aurora I/O-Optimized instance hour. Aurora Standard uses the
#: single-AZ RDS prefix.
AURORA_IO_OPTIMIZED_INSTANCE = "InstanceUsageIOOptimized:"

#: Aurora Serverless v2 usage types, for Standard and I/O-Optimized.
_AURORA_SERVERLESS = "Aurora:ServerlessV2Usage"
_AURORA_SERVERLESS_IO_OPTIMIZED = "Aurora:ServerlessV2IOOptimizedUsage"


@dataclass(frozen=True)
class ClusterMeters:
    """The usage types of a database cluster whose instances share one storage volume."""

    storage: str
    io_optimized_storage: str
    io_requests: str
    backup: str


AURORA_CLUSTER_METERS = ClusterMeters(
    storage="Aurora:StorageUsage",
    io_optimized_storage="Aurora:IO-OptimizedStorageUsage",
    io_requests="Aurora:StorageIOUsage",
    backup="Aurora:BackupUsage",
)


def aurora_instance(db_instance_class: str, region: str, *, io_optimized: bool) -> str:
    """Return the usage type of a provisioned Aurora instance hour."""
    prefix = AURORA_IO_OPTIMIZED_INSTANCE if io_optimized else _RDS_INSTANCE_SINGLE_AZ
    return regional(f"{prefix}{rds_instance_class(db_instance_class)}", region)


def aurora_serverless(region: str, *, io_optimized: bool) -> str:
    """Return the usage type of an Aurora Serverless v2 ACU-hour."""
    return regional(_AURORA_SERVERLESS_IO_OPTIMIZED if io_optimized else _AURORA_SERVERLESS, region)


#: RDS Extended Support engine labels: the CUR usage-type spelling of each
#: engine that offers extended support.
_RDS_EXTENDED_SUPPORT_ENGINES: dict[str, str] = {
    "mysql": "MySQL",
    "postgres": "PostgreSQL",
}


def rds_extended_support(engine: str, engine_version: str, tier: str, region: str) -> str:
    """Return the RDS Extended Support usage type.

    AWS names the surcharge after the engine's major version:
    ``ExtendedSupport:Yr1-Yr2:MySQL5.7``, ``ExtendedSupport:Yr3:PostgreSQL11``.
    MySQL's major version is the first two dot components (``8.0``); PostgreSQL's
    is the first (``11``, ``14``).

    Args:
        engine: CURGen engine name, ``mysql`` or ``postgres``.
        engine_version: Full engine version, e.g. ``5.7.44`` or ``11.22``.
        tier: ``yr3`` for Year 3 pricing, anything else for Year 1 and Year 2.
        region: An AWS region code.

    Returns:
        ``ExtendedSupport:Yr1-Yr2:MySQL5.7`` in us-east-1, region-prefixed
        (``EU-ExtendedSupport:...``) elsewhere.
    """
    engine_label = _RDS_EXTENDED_SUPPORT_ENGINES.get(engine, engine)
    parts = engine_version.split(".")
    version = ".".join(parts[:2]) if engine == "mysql" else parts[0]
    tier_label = "Yr3" if tier == "yr3" else "Yr1-Yr2"
    return regional(f"ExtendedSupport:{tier_label}:{engine_label}{version}", region)


def opensearch_node_type(instance_type: str) -> str:
    """Return the node type without OpenSearch's trailing ``.search`` suffix."""
    return instance_type.removesuffix(".search")


def opensearch_instance(instance_type: str, region: str) -> str:
    """Return the OpenSearch instance usage type, e.g. ``ESInstance:m5.large``.

    AWS's usage type omits the ``.search`` suffix the instance type itself
    keeps. Dedicated master nodes use the same usage type as data nodes of
    their type.
    """
    return regional(f"ESInstance:{opensearch_node_type(instance_type)}", region)


def opensearch_storage(volume_type: str, region: str) -> str:
    """Return the OpenSearch EBS storage usage type, e.g. ``ES:GP3-Storage``."""
    return regional(_ES_STORAGE.get(volume_type, f"ES:{volume_type.upper()}-Storage"), region)


#: SageMaker use -> (usage-type base, suffix AWS appends to the instance type in the
#: ``instanceType`` attribute).
_SAGEMAKER_USES: dict[str, tuple[str, str]] = {
    "inference": ("Host", "Hosting"),
    "notebook": ("Notebk", "Notebook"),
    "training": ("Train", "Training"),
    "processing": ("Processing", "Processing"),
    "transform": ("Tsform", "BatchTransform"),
}

#: Families whose training rows spell the suffix ``-training`` in the price list.
_SAGEMAKER_LOWER_CASE_TRAINING: frozenset[str] = frozenset({"g6", "p5"})


def sagemaker_instance(use: str, instance_type: str, region: str) -> str:
    """Return the SageMaker instance usage type, e.g. ``USE1-Host:ml.m5.xlarge``."""
    return always_short(f"{_SAGEMAKER_USES[use][0]}:{instance_type}", region)


def sagemaker_instance_attribute(use: str, instance_type: str) -> str:
    """Return AWS's ``instanceType`` attribute, e.g. ``ml.m5.xlarge-Hosting``.

    The attribute names the use as well as the size, unlike every other service's.
    """
    suffix = _SAGEMAKER_USES[use][1]
    family = instance_type.removeprefix("ml.").partition(".")[0]
    if use == "training" and family in _SAGEMAKER_LOWER_CASE_TRAINING:
        suffix = suffix.lower()
    return f"{instance_type}-{suffix}"


def sqs_requests(fifo: bool, region: str) -> str:
    """Return the SQS request usage type.

    us-east-1 requests are priced under ``Requests-RBP`` / ``Requests-FIFO-RBP`` in
    the current offer; every other region uses ``<prefix>-Requests-Tier1`` /
    ``<prefix>-Requests-FIFO-Tier1``. Both carry the same first-tier rate.
    """
    if region == "us-east-1":
        return "Requests-FIFO-RBP" if fifo else "Requests-RBP"
    return regional("Requests-FIFO-Tier1" if fifo else "Requests-Tier1", region)
