"""CloudFront's edge geographies, which its rows name instead of an AWS Region.

CloudFront prices by where a viewer's request is served, and its usage types start with
that geography (``EU-DataTransfer-Out-Bytes``). The region of the distribution's account
plays no part, so both renderers look the geography up here from the usage type.
"""

from __future__ import annotations

from typing import Final, NamedTuple

from curgen.focus_metadata import focus_region_name

CLOUDFRONT_PRODUCT_CODE: Final = "AmazonCloudFront"

#: The price list's ``Location Type`` for an edge geography.
EDGE_LOCATION_TYPE: Final = "AWS Edge Location"


class EdgeGeography(NamedTuple):
    """How AWS names one edge geography.

    Attributes:
        name: The price list's location name, also FOCUS's ``RegionName``.
        focus_region_id: The one region code AWS's FOCUS export puts in ``RegionId`` for
            the whole geography. The price list and CUR 2.0 give a geography no region code.
    """

    name: str
    focus_region_id: str


#: Edge geography by usage-type prefix. Names are those of the AmazonCloudFront price list.
#: Region IDs are those of the FinOps Foundation's sample of an AWS FOCUS export
#: (https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data).
EDGE_GEOGRAPHIES: Final[dict[str, EdgeGeography]] = {
    "AP": EdgeGeography("Asia Pacific", "ap-southeast-1"),
    "AU": EdgeGeography("Australia", "ap-southeast-2"),
    "CA": EdgeGeography("Canada", "ca-central-1"),
    "EU": EdgeGeography("Europe", "eu-west-1"),
    "IN": EdgeGeography("India", "ap-south-1"),
    "JP": EdgeGeography("Japan", "ap-northeast-1"),
    "ME": EdgeGeography("Middle East", "me-south-1"),
    "SA": EdgeGeography("South America", "sa-east-1"),
    "US": EdgeGeography("United States", "us-east-1"),
    "ZA": EdgeGeography("South Africa", "af-south-1"),
}


def edge_geography(product_code: str, usage_type: str) -> EdgeGeography | None:
    """Return the edge geography a row is billed in.

    Args:
        product_code: The row's ``line_item_product_code``.
        usage_type: The row's AWS usage type, prefix included.

    Returns:
        The geography, or ``None`` for another product or an unknown prefix.
    """
    if product_code != CLOUDFRONT_PRODUCT_CODE:
        return None
    return EDGE_GEOGRAPHIES.get(usage_type.partition("-")[0])


def focus_region(
    product_code: str, usage_type: str, region: str | None
) -> tuple[str | None, str | None]:
    """Return a usage row's ``RegionId`` and ``RegionName``, both null when it has no region.

    A CloudFront row belongs to an edge geography, not to its account's region, and gets
    the region ID AWS's export gives that geography.

    Args:
        product_code: The row's AWS product code.
        usage_type: The row's AWS usage type, prefix included.
        region: The resource's region, if it has one.
    """
    geography = edge_geography(product_code, usage_type)
    if geography is not None:
        return geography.focus_region_id, geography.name
    return (region, focus_region_name(region)) if region else (None, None)
