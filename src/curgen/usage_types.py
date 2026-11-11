"""AWS CUR 2.0 usage-type spelling.

AWS prefixes ``line_item_usage_type`` with a region code outside us-east-1
(``USW2-BoxUsage:m5.large``, ``EU-BoxUsage:m5.large``, ``APS1-NatGateway-Hours``)
and usually leaves us-east-1 unprefixed. Three services are different:

* API Gateway and Secrets Manager prefix us-east-1 too (``USE1-...``).
* KMS uses the full region name for every region (``us-east-1-KMS-Keys``).
* Bedrock usage types already carry the exporter's prefix and must not be
  prefixed again.

CloudFront is priced by edge geography rather than region code; its base names
are aligned but the geography prefix is deferred.

The prefix table was derived from the AWS Price List ``usagetype`` and
``regionCode`` pairs for the 36 standard regions in ``pricing/aws_pricing.json``.
Local Zones, Wavelength Zones and Outposts are not modeled.
"""

from __future__ import annotations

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

    Used by API Gateway and Secrets Manager, whose us-east-1 price-list usage
    types carry the ``USE1-`` prefix.

    Args:
        base: The AWS usage-type base name, e.g. ``ApiGatewayRequest``.
        region: An AWS region code.

    Returns:
        ``USE1-ApiGatewayRequest`` in us-east-1, ``EU-...`` in eu-west-1.
    """
    prefix = "USE1" if region == "us-east-1" else REGION_PREFIX.get(region, "")
    return f"{prefix}-{base}" if prefix else base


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

#: EBS volume types whose usage-type suffix differs from the volume type name.
_EBS_SUFFIX: dict[str, str] = {"io1": "piops"}

#: RDS storage and provisioned-IOPS usage types per storage type.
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

#: OpenSearch EBS storage usage types per volume type.
_ES_STORAGE: dict[str, str] = {
    "gp2": "ES:GP2-Storage",
    "gp3": "ES:GP3-Storage",
    "io1": "ES:PIOPS-Storage",
    "standard": "ES:Magnetic-Storage",
}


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


def rds_storage(storage_type: str, region: str) -> str:
    """Return the RDS storage usage type, e.g. ``RDS:PIOPS-Storage`` for io1."""
    return regional(_RDS_STORAGE.get(storage_type, f"RDS:{storage_type.upper()}-Storage"), region)


def rds_iops(storage_type: str, region: str) -> str | None:
    """Return the RDS provisioned-IOPS usage type, or ``None`` if the type bills none.

    gp2 storage includes its IOPS in the per-GB rate, so AWS has no IOPS usage type.
    """
    base = _RDS_IOPS.get(storage_type)
    return regional(base, region) if base else None


def opensearch_instance(instance_type: str, region: str) -> str:
    """Return the OpenSearch instance usage type, e.g. ``ESInstance:m5.large.search``.

    Dedicated master nodes use the same usage type as data nodes of their type.
    """
    return regional(f"ESInstance:{instance_type}", region)


def opensearch_storage(volume_type: str, region: str) -> str:
    """Return the OpenSearch EBS storage usage type, e.g. ``ES:GP3-Storage``."""
    return regional(_ES_STORAGE.get(volume_type, f"ES:{volume_type.upper()}-Storage"), region)


def sqs_requests(fifo: bool, region: str) -> str:
    """Return the SQS request usage type.

    us-east-1 requests are priced under ``Requests-RBP`` / ``Requests-FIFO-RBP`` in
    the current offer; every other region uses ``<prefix>-Requests-Tier1`` /
    ``<prefix>-Requests-FIFO-Tier1``. Both carry the same first-tier rate.
    """
    if region == "us-east-1":
        return "Requests-FIFO-RBP" if fifo else "Requests-RBP"
    return regional("Requests-FIFO-Tier1" if fifo else "Requests-Tier1", region)
