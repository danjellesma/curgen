"""Pricing data loader for CURGen.

This module provides the PricingLoader class for loading and querying
AWS pricing data from local JSON files. Supports offline operation
as required by the CURGen architecture.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from curgen import usage_types
from curgen.ai_models import model_identity
from curgen.data import PRICING_JSON
from curgen.edge_geography import EDGE_GEOGRAPHIES
from curgen.s3_storage import AccessTiers, S3Charge
from curgen.usage_types import (
    AURORA_CLUSTER_METERS,
    RESERVATION_USAGE,
    UNUSED_RESERVATION_USAGE,
    ClusterMeters,
    always_short,
    aurora_instance,
    aurora_serverless,
    ebs_iops,
    ebs_operation,
    ebs_throughput,
    ebs_volume,
    ec2_operation,
    elasticache_operation,
    elb_operation,
    inter_region_transfer,
    inter_region_transfer_type,
    opensearch_instance,
    opensearch_storage,
    rds_extended_support,
    rds_instance,
    rds_iops,
    rds_operation,
    rds_storage,
    region_name,
    regional,
    s3_storage,
    s3_storage_class_attribute,
    sagemaker_instance,
    sagemaker_instance_attribute,
    sqs_requests,
)

logger = logging.getLogger(__name__)

DEFAULT_HOURLY_PRICE = 0.10
#: Athena rates used, and reported as a pricing fallback, where the artifact has none.
#: Several regions sell no capacity reservations.
DEFAULT_ATHENA_PRICE_PER_TB = 5.0
DEFAULT_ATHENA_CAPACITY_PRICE_PER_DPU_HOUR = 0.30
#: AWS Glue rates used, and reported as a pricing fallback, where the artifact has none.
#: Several regions do not sell Flex jobs.
DEFAULT_GLUE_ETL_PRICE_PER_DPU_HOUR = 0.44
DEFAULT_GLUE_FLEX_PRICE_PER_DPU_HOUR = 0.29
DEFAULT_GLUE_CRAWLER_PRICE_PER_DPU_HOUR = 0.44
DEFAULT_GLUE_CATALOG_PRICE_PER_100000_OBJECTS = 1.0
DEFAULT_GLUE_CATALOG_PRICE_PER_MILLION_REQUESTS = 1.0
DEFAULT_BEDROCK_INPUT_PRICE = 1.0  # USD per million tokens
DEFAULT_BEDROCK_OUTPUT_PRICE = 3.0  # USD per million tokens
#: Units in one FOCUS price block for Bedrock tokens (prices are per million).
_BEDROCK_PRICING_BLOCK = 1_000_000
#: EKS extended-support surcharge per cluster-hour, on top of the cluster hour.
DEFAULT_EKS_EXTENDED_SUPPORT_HOURLY_PRICE = 0.50
#: RDS Extended Support rates per vCPU-hour, keyed by pricing-artifact key.
DEFAULT_RDS_EXTENDED_SUPPORT_RATES: dict[str, float] = {
    "mysql_yr1_yr2_per_vcpu_hour": 0.10,
    "mysql_yr3_per_vcpu_hour": 0.20,
    "postgres_yr1_yr2_per_vcpu_hour": 0.10,
    "postgres_yr3_per_vcpu_hour": 0.20,
}
#: Fallback vCPU count when the instance class is absent from the artifact.
DEFAULT_RDS_VCPUS = 2

#: AWS's regional data-transfer rate, per GB, in each direction. The artifact
#: carries one top-level value because AWS publishes the same $0.01/GB in every
#: standard region and has no tier for traffic between Availability Zones.
DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB = 0.01

#: Fallback inter-region rate, per GB sent, when the artifact has none for the
#: source region: what us-east-1 and most other regions charge.
DEFAULT_INTER_REGION_DATA_TRANSFER_PER_GB = 0.02

#: Most metrics a CloudWatch dashboard can show and still be metered as a basic one.
CLOUDWATCH_BASIC_DASHBOARD_METRICS = 50

#: CloudFront's CUR 2.0 usage types carry the edge-geography prefix rather than
#: the AWS region code (``US-DataTransfer-Out-Bytes``, ``EU-Requests-Tier2-HTTPS``).
#: The region-to-geography table matches the one recorded in
#: ``pricing/aws_pricing.json`` ``provenance.curation_notes``, which the CloudFront
#: rates already follow, so a row's prefix and its rate agree. ``regional()``
#: would wrongly emit the region's short code.
_CLOUDFRONT_EDGE_PREFIX_BY_REGION: dict[str, str] = {
    **dict.fromkeys(
        (
            "us-east-1",
            "us-east-2",
            "us-west-1",
            "us-west-2",
            "us-gov-east-1",
            "us-gov-west-1",
            "mx-central-1",
        ),
        "US",
    ),
    **dict.fromkeys(("ca-central-1", "ca-west-1"), "CA"),
    **dict.fromkeys(
        (
            "eu-central-1",
            "eu-central-2",
            "eu-north-1",
            "eu-south-1",
            "eu-south-2",
            "eu-west-1",
            "eu-west-2",
            "eu-west-3",
        ),
        "EU",
    ),
    **dict.fromkeys(("il-central-1", "me-central-1", "me-south-1"), "ME"),
    "af-south-1": "ZA",
    "sa-east-1": "SA",
    **dict.fromkeys(("ap-northeast-1", "ap-northeast-3"), "JP"),
    **dict.fromkeys(("ap-south-1", "ap-south-2"), "IN"),
    **dict.fromkeys(("ap-southeast-2", "ap-southeast-4", "ap-southeast-6"), "AU"),
    **dict.fromkeys(
        (
            "ap-east-1",
            "ap-east-2",
            "ap-northeast-2",
            "ap-southeast-1",
            "ap-southeast-3",
            "ap-southeast-5",
            "ap-southeast-7",
        ),
        "AP",
    ),
}


#: CloudFront's data transfer tiers after the first: the monthly GB each starts at and its key
#: in the pricing artifact.
_CLOUDFRONT_DATA_TRANSFER_TIERS: tuple[tuple[int, str], ...] = (
    (10 * 1024, "data_transfer_next_40tb_per_gb"),
    (50 * 1024, "data_transfer_next_100tb_per_gb"),
    (150 * 1024, "data_transfer_next_350tb_per_gb"),
    (500 * 1024, "data_transfer_next_524tb_per_gb"),
    (1024 * 1024, "data_transfer_over_1024tb_per_gb"),
    (5120 * 1024, "data_transfer_over_5120tb_per_gb"),
)


def _cloudfront_edge_prefix(region: str) -> str:
    """Return the CloudFront edge-geography usage-type prefix for ``region``.

    Unknown regions fall back to ``US``, the geography CloudFront pricing also
    falls back to.
    """
    return _CLOUDFRONT_EDGE_PREFIX_BY_REGION.get(region, "US")


def _cloudfront_geography_region(region: str) -> str:
    """Return the region ID FOCUS gives the edge geography ``region`` is billed in."""
    return EDGE_GEOGRAPHIES[_cloudfront_edge_prefix(region)].focus_region_id


#: Ordered substring rules mapping CUR/AWS usage-type spelling to a
#: vendor-neutral FOCUS meter label. Matching is case-insensitive, so region
#: prefixes (``USW2-``, ``USE1-``, ``us-east-1-``) do not need stripping. A
#: more specific rule must precede a more general one: ``EBS:VolumeP-IOPS``
#: before ``EBS:VolumeUsage``, and ``-Storage`` before ``PIOPS``.
_FOCUS_METER_RULES: tuple[tuple[str, str], ...] = (
    # ECS Fargate
    ("fargate-vcpu", "vCPU Usage"),
    ("fargate-gb", "Memory Usage"),
    # EBS
    ("volumep-iops", "Provisioned IOPS"),
    ("volumep-throughput", "Provisioned Throughput"),
    ("ebs:volumeusage", "Block Volume Usage"),
    # Aurora, before the general storage rules that its I/O meter would match.
    ("aurora:storageio", "I/O Requests"),
    ("aurora:backupusage", "Backup Storage"),
    ("aurora:serverlessv2", "Compute Usage"),
    ("aurora:", "Storage"),
    # RDS / OpenSearch storage, including RDS PIOPS-Storage.
    ("rds:chargedbackupusage", "Backup Storage"),
    ("-storage", "Storage"),
    ("piops", "Provisioned IOPS"),
    # Compute / node usage.
    ("amazoneks-hours", "Cluster Usage"),
    ("esinstance", "Compute Usage"),
    ("spotusage", "Compute Usage"),
    ("boxusage", "Compute Usage"),
    ("unusedbox", "Compute Usage"),
    ("instanceusage", "Compute Usage"),
    ("multi-azusage", "Compute Usage"),
    ("nodeusage", "Compute Usage"),
    ("node:", "Compute Usage"),
    ("lambda-gb-second", "Compute Usage"),
    # Security services.
    ("kms-keys", "Key Storage"),
    ("kms-request", "API Requests"),
    ("awssecretsmanager-secrets", "Secret Storage"),
    ("awssecretsmanagerapirequest", "API Requests"),
    # API Gateway.
    ("apigatewaymessage", "Message Units"),
    ("apigatewayminute", "Connection Minutes"),
    ("apigateway", "API Requests"),
    # Bedrock token metres; the usage type embeds the model name and uses
    # hyphen, underscore and camel-case spellings across offers.
    ("-cache-read", "Cache Read Input Tokens"),
    ("_cache_read", "Cache Read Input Tokens"),
    ("cacheread", "Cache Read Input Tokens"),
    ("-cache-write", "Cache Write Input Tokens"),
    ("_cache_write", "Cache Write Input Tokens"),
    ("cachewrite", "Cache Write Input Tokens"),
    ("-input-tokens", "Input Tokens"),
    ("_input_tokens", "Input Tokens"),
    ("inputtokencount", "Input Tokens"),
    ("-output-tokens", "Output Tokens"),
    ("_output_tokens", "Output Tokens"),
    ("outputtokencount", "Output Tokens"),
    ("batchoutputtokens", "Output Tokens"),
    # DynamoDB capacity/request units.
    ("readcapacityunit", "Read Capacity Units"),
    ("writecapacityunit", "Write Capacity Units"),
    ("readrequestunits", "Read Request Units"),
    ("writerequestunits", "Write Request Units"),
    # Networking.
    ("natgateway-bytes", "Data Transfer"),
    ("natgateway-hours", "Network Connectivity"),
    ("vpcendpoint-bytes", "Data Transfer"),
    ("vpcendpoint-hours", "Network Connectivity"),
    ("transitgateway-bytes", "Data Transfer"),
    ("transitgateway-hours", "Network Connectivity"),
    ("publicipv4", "Public IPv4 Address"),
    ("datatransfer", "Data Transfer"),
    ("loadbalancerusage", "Load Balancer Usage"),
    ("lcuusage", "Load Balancer Capacity Units"),
    # Object storage and log storage. DynamoDB and CloudWatch Logs reuse
    # TimedStorage-ByteHrs, so they pass an explicit meter.
    ("timedstorage", "Object Storage"),
    ("dataprocessing", "Log Ingestion"),
    # Requests (Lambda, SQS, SNS, S3, KMS, API Gateway, Secrets Manager).
    ("request", "API Requests"),
)


@functools.lru_cache(maxsize=1024)
def default_focus_meter(usage_type: str) -> str:
    """Map a CUR/AWS usage type to a vendor-neutral FOCUS meter label.

    FOCUS renderers must not read ``usage_type`` directly, so every priced
    ``LineItem`` carries this label instead. The mapping is
    total: unknown usage types (including the empty string) return ``"Usage"``
    rather than an empty string, which keeps ``SkuMeter`` non-null whenever a
    ``SkuId`` can be built.

    Args:
        usage_type: An AWS usage type, e.g. ``BoxUsage:m5.large``,
            ``USW2-EBS:VolumeP-IOPS.gp3`` or ``use1-ApiGatewayMessage``.

    Returns:
        A stable FOCUS meter label such as ``"Compute Usage"``.
    """
    normalised = usage_type.lower()
    for fragment, meter in _FOCUS_METER_RULES:
        if fragment in normalised:
            return meter
    return "Usage"


@dataclass(frozen=True)
class VolumeTier:
    """A monthly volume tier after the first.

    Attributes:
        above: The month's usage at which the tier starts.
        rate: Price per unit within the tier.
    """

    above: Decimal
    rate: Decimal


@dataclass(frozen=True)
class LineItem:
    """One line item representing a priced usage component for a resource over an interval.

    usage_type and operation are AWS vocabulary required for CUR/CUR 2.0 rendering.
    The FOCUS renderer derives from ``meter``, ``unit``, ``quantity``, ``rate``,
    ``product_attributes``, ``pricing_block`` and ``focus_properties``. An empty
    ``meter`` is filled from :func:`default_focus_meter` in ``__post_init__``; an
    explicit label wins.

    ``pricing_block`` is the number of units one FOCUS price block covers (1 for
    every service except Amazon Bedrock tokens, which price by 1,000,000). The
    FOCUS renderer scales the block rate and pricing quantity by it and hashes
    them into ``SkuPriceId``; CUR 2.0 ignores it. ``focus_properties`` are
    FOCUS-defined ``SkuPriceDetails`` properties (such as ``TokenDirection``),
    emitted by the FOCUS renderer only and folded into ``SkuPriceDetails``.

    ``rate`` is the first tier's rate of a meter AWS prices by monthly volume, and
    ``tiers`` holds the later ones for :mod:`curgen.usage_tiers` to apply.
    """

    usage_type: str
    operation: str
    unit: str
    quantity: Decimal
    rate: Decimal
    product_attributes: dict[str, str] = field(default_factory=dict)
    meter: str = ""
    public_on_demand_rate: Decimal | None = None
    pricing_block: int = 1
    focus_properties: dict[str, str] = field(default_factory=dict)
    tiers: tuple[VolumeTier, ...] = ()

    @property
    def on_demand_rate(self) -> Decimal:
        """The public on-demand rate this line item's row reports.

        Equal to :attr:`rate` for on-demand usage; for Spot usage it is the
        on-demand rate the Spot rate was discounted from.
        """
        return self.rate if self.public_on_demand_rate is None else self.public_on_demand_rate

    @property
    def public_on_demand_cost(self) -> Decimal:
        """The total cost at the public on-demand rate."""
        return self.quantity * self.on_demand_rate

    def __post_init__(self) -> None:
        """Fill an omitted FOCUS meter label from the usage type."""
        if not self.meter:
            object.__setattr__(self, "meter", default_focus_meter(self.usage_type))

    @property
    def cost(self) -> Decimal:
        """The total cost for this line item (quantity * rate)."""
        return self.quantity * self.rate


def _sum_line_items(items: list[LineItem]) -> float:
    """Sum the costs of a list of line items into a float.

    Explicit rounding boundary: Decimal cost values are summed in Decimal
    arithmetic, then converted to float. For single-item passthroughs with
    exact Decimal(str(price)), this roundtrips to the exact float bit-for-bit.
    """
    total = sum((item.cost for item in items), Decimal("0"))
    return float(total)


sum_line_items = _sum_line_items


def _decimal_rate(value: Any) -> Decimal:
    """Convert a looked-up price to Decimal, raising TypeError or ValueError on a bad one."""
    return Decimal(str(float(value)))


def _is_price(value: Any) -> bool:
    """Return whether a pricing file's value can be used as a number."""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


#: EBS volume types that bill provisioned IOPS / throughput above the included baseline.
_EBS_IOPS_BILLED = frozenset({"gp3", "io1", "io2"})
_EBS_THROUGHPUT_BILLED = frozenset({"gp3"})

#: CUR ``line_item_operation`` for an EC2 instance hour, per operating system.
EC2_OPERATION_BY_OS: dict[str, str] = usage_types.EC2_OPERATION_BY_OS

#: Ten-decimal precision Spot rates are rounded to, matching rendered rates.
_SPOT_RATE_QUANTUM = Decimal("0.0000000001")


#: Price key and us-east-1 rate of each Intelligent-Tiering access tier below Frequent Access.
_S3_ACCESS_TIER_PRICES: dict[str, tuple[str, float]] = {
    "infrequent": ("infrequent_access_per_gb_month", 0.0125),
    "archive_instant": ("archive_instant_access_per_gb_month", 0.004),
    "archive": ("archive_access_per_gb_month", 0.0036),
    "deep_archive": ("deep_archive_access_per_gb_month", 0.00099),
}
#: us-east-1 rates of S3 retrieval, early deletion and lifecycle transitions.
_S3_RETRIEVAL_DEFAULTS = {"STANDARD_IA": 0.01, "ONEZONE_IA": 0.01, "GLACIER_IR": 0.03}
_S3_EARLY_DELETE_DEFAULTS = {
    "STANDARD_IA": 0.0125,
    "ONEZONE_IA": 0.01,
    "GLACIER_IR": 0.004,
    "GLACIER": 0.0036,
}
_S3_TRANSITION_DEFAULTS = {
    "STANDARD_IA": 0.01,
    "ONEZONE_IA": 0.01,
    "INTELLIGENT_TIERING": 0.01,
    "GLACIER_IR": 0.02,
    "GLACIER": 0.03,
    "DEEP_ARCHIVE": 0.05,
}


def _billed_ebs_items(items: list[LineItem], volume_type: str) -> list[LineItem]:
    """Keep the storage item plus the IOPS/throughput items the volume type bills.

    ``items`` is ``[storage, iops, throughput]``. gp2, st1 and sc1 have no IOPS
    or throughput usage type in AWS, so emitting zero-quantity rows for them
    would invent usage types.
    """
    kept = [items[0]]
    if volume_type in _EBS_IOPS_BILLED:
        kept.append(items[1])
    if volume_type in _EBS_THROUGHPUT_BILLED:
        kept.append(items[2])
    return kept


def _single_line_item(
    usage_type: str,
    operation: str,
    price: float,
    unit: str = "Hrs",
    product_attributes: dict[str, str] | None = None,
) -> list[LineItem]:
    """Helper to wrap a computed float price into a single LineItem for passthrough."""
    rate = Decimal(str(price))
    return [
        LineItem(
            usage_type=usage_type,
            operation=operation,
            unit=unit,
            quantity=Decimal("1"),
            rate=rate,
            product_attributes=product_attributes or {},
        )
    ]


def _ecs_fargate_line_items(
    vcpu: float,
    cpu_rate: float,
    memory_gb: float,
    memory_rate: float,
    cpu: str,
    memory: str,
    region: str,
    spot: bool,
) -> list[LineItem]:
    """Build the 2-component (vCPU, memory) LineItem list for an ECS Fargate task."""
    product_attributes = {"cpu": cpu, "memory": memory, "region": region, "spot": str(spot)}
    return [
        LineItem(
            usage_type=always_short("Fargate-vCPU-Hours:perCPU", region),
            operation="FargateTask",
            unit="hours",
            quantity=Decimal(str(vcpu)),
            rate=Decimal(str(cpu_rate)),
            product_attributes=product_attributes,
        ),
        LineItem(
            usage_type=always_short("Fargate-GB-Hours", region),
            operation="FargateTask",
            unit="hours",
            quantity=Decimal(str(memory_gb)),
            rate=Decimal(str(memory_rate)),
            product_attributes=product_attributes,
        ),
    ]


def nodes_per_instance_type(type_count: int, desired_size: int) -> list[int]:
    """Split a node group's nodes over its instance types.

    Every type gets an even share and the first type also gets the remainder, so
    the counts always total ``desired_size``. A type can have zero nodes. Pricing and
    split cost allocation both use this, so allocated capacity matches billed nodes.
    """
    if type_count == 0:
        return []
    share, remainder = divmod(desired_size, type_count)
    return [share + remainder] + [share] * (type_count - 1)


def _cluster_line_items(
    meters: ClusterMeters,
    *,
    region: str,
    engine: str,
    shared_operation: str,
    engine_operation: str,
    io_optimized: bool,
    storage_gb: int,
    storage_rate: Any,
    monthly_io_requests: int,
    io_rate_per_million: Any | None,
    backup_storage_gb: int,
    backup_rate: Any,
) -> list[LineItem]:
    """Build what a database cluster bills for the volume its instances share.

    Nothing here is specific to Aurora but the ``meters`` and rates passed in.

    Args:
        meters: The service's usage types.
        region: AWS region.
        engine: Database engine.
        shared_operation: Operation of Standard storage and I/O rows.
        engine_operation: Operation of I/O-Optimized storage and backup rows.
        io_optimized: Whether storage bills at the I/O-Optimized rate.
        storage_gb: Size of the shared volume in GB.
        storage_rate: USD per GB-month for the configuration in use.
        monthly_io_requests: I/O requests per month.
        io_rate_per_million: USD per million requests, or None when I/O is not billed.
        backup_storage_gb: Billed backup storage in GB.
        backup_rate: USD per GB-month.

    Returns:
        Storage, then I/O if billed, then backup.
    """
    hours_per_month = Decimal("730")
    attributes = {"region": region, "engine": engine}
    items = [
        LineItem(
            usage_type=regional(
                meters.io_optimized_storage if io_optimized else meters.storage, region
            ),
            operation=engine_operation if io_optimized else shared_operation,
            unit="GB-Mo",
            quantity=Decimal(storage_gb) / hours_per_month,
            rate=Decimal(str(storage_rate)),
            product_attributes=attributes,
        )
    ]
    if io_rate_per_million is not None:
        items.append(
            LineItem(
                usage_type=regional(meters.io_requests, region),
                operation=shared_operation,
                unit="IOs",
                quantity=Decimal(monthly_io_requests) / hours_per_month,
                rate=Decimal(str(io_rate_per_million)) / Decimal(1_000_000),
                product_attributes=attributes,
            )
        )
    items.append(
        LineItem(
            usage_type=regional(meters.backup, region),
            operation=engine_operation,
            unit="GB-Mo",
            quantity=Decimal(backup_storage_gb) / hours_per_month,
            rate=Decimal(str(backup_rate)),
            product_attributes=attributes,
        )
    )
    return items


class PricingLoader:
    """Loads and queries AWS pricing data from local JSON files.

    The pricing data is loaded once during initialization and cached
    in memory for fast lookups during simulation.

    Attributes:
        pricing_data: The raw pricing data loaded from JSON.
    """

    def __init__(self, pricing_file: Path | None = None) -> None:
        """Initialize the PricingLoader with pricing data.

        Args:
            pricing_file: Path to the pricing JSON file. If None, uses
                the default pricing file in the pricing/ directory.
        """
        if pricing_file is None:
            # Bundled price snapshot; see curgen.data for checkout-vs-wheel resolution.
            pricing_file = PRICING_JSON

        self.pricing_data: dict[str, Any] = self._load_pricing_data(pricing_file)

        # Per-instance memoization of pricing lookups. price_*() methods
        # re-derive from self.pricing_data on every call, but the
        # price-determining input space (region + instance type / sizing
        # attributes) repeats heavily across resources and, after the interval
        # ledger, across intervals. Each lookup is therefore memoized:
        #   - functools.lru_cache for the 25 services whose cache-key
        #     arguments are all hashable;
        #   - an explicit dict memo for price_eks_nodegroup(), whose
        #     instance_types list argument is unhashable.
        # The lru_cache wrappers bind this instance's methods and live on the
        # instance, so loaders built from different pricing files never share
        # entries. price_*() returns a defensive copy of the cached list;
        # get_*_hourly_price() sums that copy, so wrapper floats are
        # bit-identical to the uncached computation.
        self._price_ec2_cache = functools.lru_cache(maxsize=None)(self._price_ec2_uncached)
        self._price_ec2_spot_cache = functools.lru_cache(maxsize=None)(
            self._price_ec2_spot_uncached
        )
        self._price_lambda_cache = functools.lru_cache(maxsize=None)(self._price_lambda_uncached)
        self._lambda_hourly_price_cache = functools.lru_cache(maxsize=16384)(
            self._lambda_hourly_price_uncached
        )
        self._lambda_coefficients_cache = functools.lru_cache(maxsize=1024)(
            self._lambda_cost_coefficients
        )
        self._price_dynamodb_cache = functools.lru_cache(maxsize=None)(
            self._price_dynamodb_uncached
        )
        self._price_ebs_cache = functools.lru_cache(maxsize=None)(self._price_ebs_uncached)
        self._price_ebs_snapshot_cache = functools.lru_cache(maxsize=None)(
            self._price_ebs_snapshot_uncached
        )
        self._price_elb_cache = functools.lru_cache(maxsize=None)(self._price_elb_uncached)
        self._price_eks_cluster_cache = functools.lru_cache(maxsize=None)(
            self._price_eks_cluster_uncached
        )
        self._price_ecs_fargate_cache = functools.lru_cache(maxsize=None)(
            self._price_ecs_fargate_uncached
        )
        self._price_ecs_service_cache = functools.lru_cache(maxsize=None)(
            self._price_ecs_service_uncached
        )
        self._price_opensearch_cache = functools.lru_cache(maxsize=None)(
            self._price_opensearch_uncached
        )
        self._price_elasticache_cache = functools.lru_cache(maxsize=None)(
            self._price_elasticache_uncached
        )
        self._price_redshift_cache = functools.lru_cache(maxsize=None)(
            self._price_redshift_uncached
        )
        self._price_rds_cache = functools.lru_cache(maxsize=None)(self._price_rds_uncached)
        self._price_aurora_cluster_cache = functools.lru_cache(maxsize=None)(
            self._price_aurora_cluster_uncached
        )
        self._price_aurora_instance_cache = functools.lru_cache(maxsize=None)(
            self._price_aurora_instance_uncached
        )
        self._price_sqs_cache = functools.lru_cache(maxsize=None)(self._price_sqs_uncached)
        self._price_s3_cache = functools.lru_cache(maxsize=None)(self._price_s3_uncached)
        self._price_sns_cache = functools.lru_cache(maxsize=None)(self._price_sns_uncached)
        self._price_natgateway_cache = functools.lru_cache(maxsize=None)(
            self._price_natgateway_uncached
        )
        self._price_cloudwatchlogs_cache = functools.lru_cache(maxsize=None)(
            self._price_cloudwatchlogs_uncached
        )
        self._price_cloudwatch_metrics_cache = functools.lru_cache(maxsize=None)(
            self._price_cloudwatch_metrics_uncached
        )
        self._price_cloudwatch_alarm_cache = functools.lru_cache(maxsize=None)(
            self._price_cloudwatch_alarm_uncached
        )
        self._price_cloudwatch_dashboard_cache = functools.lru_cache(maxsize=None)(
            self._price_cloudwatch_dashboard_uncached
        )
        self._price_cloudfront_cache = functools.lru_cache(maxsize=None)(
            self._price_cloudfront_uncached
        )
        self._price_kms_cache = functools.lru_cache(maxsize=None)(self._price_kms_uncached)
        self._price_apigateway_cache = functools.lru_cache(maxsize=None)(
            self._price_apigateway_uncached
        )
        self._price_secretsmanager_cache = functools.lru_cache(maxsize=None)(
            self._price_secretsmanager_uncached
        )
        self._price_athena_workgroup_cache = functools.lru_cache(maxsize=None)(
            self._price_athena_workgroup_uncached
        )
        self._price_athena_capacity_reservation_cache = functools.lru_cache(maxsize=None)(
            self._price_athena_capacity_reservation_uncached
        )
        self._price_glue_job_cache = functools.lru_cache(maxsize=None)(
            self._price_glue_job_uncached
        )
        self._price_glue_crawler_cache = functools.lru_cache(maxsize=None)(
            self._price_glue_crawler_uncached
        )
        self._price_glue_catalog_cache = functools.lru_cache(maxsize=None)(
            self._price_glue_catalog_uncached
        )
        self._price_bedrock_cache = functools.lru_cache(maxsize=None)(self._price_bedrock_uncached)
        self._price_sagemaker_cache = functools.lru_cache(maxsize=None)(
            self._price_sagemaker_uncached
        )
        self._price_public_ipv4_cache = functools.lru_cache(maxsize=None)(
            self._price_public_ipv4_uncached
        )
        self._price_vpc_endpoint_cache = functools.lru_cache(maxsize=None)(
            self._price_vpc_endpoint_uncached
        )
        self._price_transit_gateway_attachment_cache = functools.lru_cache(maxsize=None)(
            self._price_transit_gateway_attachment_uncached
        )
        self._eks_nodegroup_memo: dict[tuple[tuple[str, ...], int, str], list[LineItem]] = {}

        # Fallback detection. Every pricing lookup that would otherwise
        # silently substitute a default when a region or key is missing from
        # pricing_data routes through _lookup(), which records the event here
        # (once per distinct (service, region, key_path), per instance) and
        # emits exactly one "Pricing fallback:" warning for it. This state is
        # per-instance (not a class or module-level cache), so two
        # PricingLoader instances in the same process never share it, and a
        # lock keeps it consistent if a loader is shared across threads.
        self._fallback_lock = threading.Lock()
        self._fallback_seen: set[tuple[str, str, str]] = set()
        self._fallback_log: list[tuple[str, str, str]] = []

    def _record_fallback(
        self, service: str, region: str, key_path: str, default: Any, *, reason: str | None = None
    ) -> None:
        """Record one pricing fallback event, warning only the first time.

        Args:
            service: The AWS service name (e.g., "ebs").
            region: The AWS region that was looked up.
            key_path: Dotted path of the missing key(s) within the region's
                pricing data (e.g., "gp3.gb_month_price").
            default: The default value that was substituted.
            reason: Human-readable reason for the miss (e.g. "region absent",
                "key absent: gb_month_price", "invalid value: ..."). Included
                in the warning only -- the recorded/returned (service, region,
                key_path) tuple is unaffected, since that's a public contract
                consumed by manifest/CLI code.
        """
        key = (service, region, key_path)
        with self._fallback_lock:
            if key in self._fallback_seen:
                return
            self._fallback_seen.add(key)
            self._fallback_log.append(key)
        logger.warning(
            "Pricing fallback: %s/%s/%s (%s), using default %r",
            service,
            region,
            key_path,
            reason or "not found",
            default,
        )

    def _traverse(self, service: str, region: str, *path: str) -> tuple[bool, str | None, Any]:
        """Follow services[service][region][*path] in pricing_data without recording.

        Returns:
            (True, None, value) if the region and every key in `path` were
            present. Otherwise (False, reason, None), where `reason` is
            "region absent" or "key absent: <first missing segment>".
        """
        services = self.pricing_data.get("services", {})
        service_data = services.get(service, {})
        if not (isinstance(service_data, dict) and region in service_data):
            return False, "region absent", None
        node: Any = service_data[region]
        for key in path:
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                return False, f"key absent: {key}", None
        return True, None, node

    def _traverse_root(self, *path: str) -> tuple[bool, str | None, Any]:
        """Follow pricing_data[*path] without recording.

        The artifact's top-level keys are not all services: ``platform_premiums``
        sits beside ``services`` and is not per region. This follows a path from
        the artifact root, where :meth:`_traverse` follows one from a region block.

        Returns:
            (True, None, value) if every key in `path` was present. Otherwise
            (False, reason, None), where `reason` is "key absent: <first
            missing segment>".
        """
        node: Any = self.pricing_data
        for key in path:
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                return False, f"key absent: {key}", None
        return True, None, node

    def _lookup(self, service: str, region: str, *path: str, default: Any) -> Any:
        """Look up services[service][region][*path] in pricing_data.

        Returns the raw leaf value unchanged (never coerced to float, so
        callers that need Decimal(str(x)) get the same bit pattern as before
        this helper existed). If the region is absent, any key along `path`
        is absent, or the value is not a number, records one fallback event
        (deduplicated on (service, region, dotted-path)) and returns
        `default` instead.

        Args:
            service: The AWS service name (e.g., "ebs").
            region: The AWS region (e.g., "us-east-1").
            *path: One or more nested dict keys to follow under the region's
                pricing data.
            default: The value to return, and to record/warn about, on a miss.

        Returns:
            The found value, or `default` if not found or not a number.
        """
        found, reason, node = self._traverse(service, region, *path)
        if found and not _is_price(node):
            found, reason = False, f"invalid value: {node!r}"
        if not found:
            self._record_fallback(service, region, ".".join(path), default, reason=reason)
            return default
        return node

    @property
    def fallbacks(self) -> list[tuple[str, str, str]]:
        """Distinct (service, region, key_path) fallbacks seen so far, in first-seen order."""
        with self._fallback_lock:
            return list(self._fallback_log)

    @property
    def fallback_count(self) -> int:
        """Number of distinct pricing fallbacks recorded so far."""
        return len(self.fallbacks)

    def _load_pricing_data(self, pricing_file: Path) -> dict[str, Any]:
        """Load pricing data from a JSON file.

        Args:
            pricing_file: Path to the pricing JSON file.

        Returns:
            The parsed pricing data dictionary.

        Raises:
            FileNotFoundError: If the pricing file does not exist.
            json.JSONDecodeError: If the file contains invalid JSON.
        """
        logger.debug("Loading pricing data from %s", pricing_file)

        with pricing_file.open("r", encoding="utf-8") as f:
            data: dict[str, Any] = json.load(f)

        logger.info(
            "Loaded pricing data version %s (last updated: %s)",
            data.get("version", "unknown"),
            data.get("last_updated", "unknown"),
        )

        return data

    def price_ec2(
        self,
        service: str = "ec2",
        region: str = "us-east-1",
        instance_type: str = "m5.large",
        operating_system: str = "Linux",
        tenancy: str = "Shared",
        purchase_option: str = "on_demand",
        spot_price_multiplier: Decimal | str | None = None,
        availability_zone: str | None = None,
    ) -> list[LineItem]:
        """Get structured line items for an EC2 instance.

        Args:
            service: The AWS service name (e.g., "ec2").
            region: The AWS region (e.g., "us-east-1").
            instance_type: The instance type (e.g., "m5.large").
            operating_system: The instance's operating system ("Linux",
                "Windows", "RHEL" or "SUSE"). "Linux" (the billing default)
                uses the entry's ``hourly_price``.
            tenancy: The instance's tenancy ("Shared", "Dedicated" or
                "Host"). "Shared" (the billing default) uses the entry's
                ``hourly_price``. Host tenancy is not priced per instance, so
                it always falls back to the Linux/Shared rate.
            purchase_option: ``"on_demand"`` (default) or ``"spot"``. Spot
                usage bills at the on-demand rate multiplied by the scenario's
                declared ``spot_price_multiplier``.
            spot_price_multiplier: The Spot multiplier for this interval's UTC
                day (``(1 - discount) * daily_factor``). Required for Spot;
                ignored for on-demand.
            availability_zone: The instance's Availability Zone. Used for the
                approximate ``:SVnnn`` suffix AWS puts on Spot operations.

        Any other (operating_system, tenancy) pair is the entry's Linux/Shared
        ``hourly_price`` plus that type's premium from the top-level
        ``platform_premiums``. A missing or invalid premium falls back to the
        Linux-only rate and is recorded as a pricing fallback. The operation
        code follows the operating system (``RunInstances:0002`` for Windows,
        for example), as AWS bills it.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        if purchase_option == "spot":
            if spot_price_multiplier is None:
                raise ValueError(
                    "price_ec2(..., purchase_option='spot') needs spot_price_multiplier"
                )
            return list(
                self._price_ec2_spot_cache(
                    service,
                    region,
                    instance_type,
                    operating_system,
                    tenancy,
                    str(spot_price_multiplier),
                    availability_zone or "",
                )
            )
        return list(
            self._price_ec2_cache(service, region, instance_type, operating_system, tenancy)
        )

    def price_capacity_reservation(
        self,
        region: str,
        instance_type: str,
        instance_count: int,
        used_count: int,
        operating_system: str = "Linux",
    ) -> list[LineItem]:
        """Get structured line items for an EC2 On-Demand Capacity Reservation.

        AWS reports the whole reservation at no charge and bills the part no instance
        fills at the instance's On-Demand rate. The part in use is billed on the
        instances themselves.

        Args:
            region: The AWS region.
            instance_type: The reserved instance type.
            instance_count: How many instances the reservation holds.
            used_count: How many of them running instances fill.
            operating_system: The reserved platform.

        Returns:
            The ``Reservation`` item, then the ``UnusedBox`` item (quantity zero when the
            reservation is full).
        """
        box = self.price_ec2(
            region=region, instance_type=instance_type, operating_system=operating_system
        )[0]
        return [
            replace(
                box,
                usage_type=regional(f"{RESERVATION_USAGE}{instance_type}", region),
                quantity=Decimal(instance_count),
                rate=Decimal("0"),
                product_attributes={**box.product_attributes, "capacity_status": "Reserved"},
            ),
            replace(
                box,
                usage_type=regional(f"{UNUSED_RESERVATION_USAGE}{instance_type}", region),
                quantity=Decimal(instance_count - used_count),
                product_attributes={**box.product_attributes, "capacity_status": "Unused"},
            ),
        ]

    def _price_ec2_spot_uncached(
        self,
        service: str,
        region: str,
        instance_type: str,
        operating_system: str,
        tenancy: str,
        spot_price_multiplier: str,
        availability_zone: str,
    ) -> list[LineItem]:
        """Build the Spot LineItem from the on-demand one and a daily multiplier.

        Args:
            service: The AWS service name.
            region: The AWS region.
            instance_type: The instance type.
            operating_system: EC2 operating system.
            tenancy: EC2 tenancy.
            spot_price_multiplier: Decimal string of the day's Spot multiplier.
            availability_zone: Resolved Availability Zone, or empty.

        Returns:
            A single Spot ``LineItem``. ``rate`` is the Spot rate;
            ``public_on_demand_rate`` keeps the undiscounted on-demand rate.
        """
        base = self._price_ec2_cache(service, region, instance_type, operating_system, tenancy)[0]
        on_demand_rate = base.rate
        multiplier = Decimal(spot_price_multiplier)
        spot_rate = (on_demand_rate * multiplier).quantize(
            _SPOT_RATE_QUANTUM, rounding=ROUND_HALF_UP
        )
        if spot_rate >= on_demand_rate:
            spot_rate = max(
                Decimal(0),
                on_demand_rate - _SPOT_RATE_QUANTUM,
            )
        return [
            LineItem(
                usage_type=regional(f"SpotUsage:{instance_type}", region),
                operation=ec2_operation(
                    operating_system,
                    spot=True,
                    availability_zone=availability_zone or None,
                ),
                unit="Hrs",
                quantity=base.quantity,
                rate=spot_rate,
                product_attributes={**base.product_attributes, "spot": "True"},
                public_on_demand_rate=on_demand_rate,
            )
        ]

    def _price_ec2_uncached(
        self,
        service: str = "ec2",
        region: str = "us-east-1",
        instance_type: str = "m5.large",
        operating_system: str = "Linux",
        tenancy: str = "Shared",
    ) -> list[LineItem]:
        """Get structured line items for an EC2 instance.

        Args:
            service: The AWS service name (e.g., "ec2").
            region: The AWS region (e.g., "us-east-1").
            instance_type: The instance type (e.g., "m5.large").
            operating_system: The instance's operating system ("Linux",
                "Windows", "RHEL" or "SUSE").
            tenancy: The instance's tenancy ("Shared", "Dedicated" or
                "Host"). Host tenancy is not priced per instance.

        Returns:
            List of LineItem objects for this instance. A missing or invalid
            platform premium falls back to the Linux/Shared ``hourly_price``
            and records a pricing fallback.
        """
        price = DEFAULT_HOURLY_PRICE
        try:
            found, reason, p = self._traverse(service, region, instance_type, "hourly_price")
            if found and p is not None:
                price = float(p)
            else:
                self._record_fallback(
                    service,
                    region,
                    f"{instance_type}.hourly_price",
                    DEFAULT_HOURLY_PRICE,
                    reason=reason,
                )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error looking up price for %s/%s/%s: %s",
                service,
                region,
                instance_type,
                e,
            )
            self._record_fallback(
                service,
                region,
                f"{instance_type}.hourly_price",
                DEFAULT_HOURLY_PRICE,
                reason=f"invalid value: {e}",
            )

        if (operating_system, tenancy) != ("Linux", "Shared"):
            # Linux/Shared is hourly_price itself. Every other platform adds a
            # per-instance-type premium, taken from the top-level
            # platform_premiums.<service>.<operating_system>.<tenancy>.<type>:
            # it is the same in every region where the type is sold, and a type
            # absent from it has no rate for that platform. Host tenancy is
            # never published per instance, so it always misses.
            premium_key = f"{instance_type}.platform_premiums.{operating_system}.{tenancy}"
            premium_reason: str | None = None
            premium: float | None = None
            try:
                premium_found, premium_reason, premium_node = self._traverse_root(
                    "platform_premiums",
                    service,
                    operating_system,
                    tenancy,
                    instance_type,
                )
                if premium_found and premium_node is not None:
                    premium = float(premium_node)
            except (KeyError, TypeError, ValueError) as e:
                premium_reason = f"invalid value: {e}"
            if premium is None:
                self._record_fallback(
                    service,
                    region,
                    premium_key,
                    price,
                    reason=premium_reason,
                )
            else:
                # Both values are 6 dp decimals; adding them as Decimals keeps
                # the caller-visible rate free of binary float tails.
                price = float(Decimal(str(price)) + Decimal(str(premium)))

        return [
            LineItem(
                usage_type=regional(f"BoxUsage:{instance_type}", region),
                operation=EC2_OPERATION_BY_OS.get(operating_system, "RunInstances"),
                unit="Hrs",
                quantity=Decimal("1"),
                rate=Decimal(str(price)),
                product_attributes={
                    "instanceType": instance_type,
                    "region": region,
                    "service": service,
                },
            )
        ]

    def price_hourly(
        self,
        service: str = "ec2",
        region: str = "us-east-1",
        instance_type: str = "m5.large",
        operating_system: str = "Linux",
        tenancy: str = "Shared",
        purchase_option: str = "on_demand",
        spot_price_multiplier: Decimal | str | None = None,
        availability_zone: str | None = None,
    ) -> list[LineItem]:
        """Alias for price_ec2."""
        return self.price_ec2(
            service=service,
            region=region,
            instance_type=instance_type,
            operating_system=operating_system,
            tenancy=tenancy,
            purchase_option=purchase_option,
            spot_price_multiplier=spot_price_multiplier,
            availability_zone=availability_zone,
        )

    def get_hourly_price(
        self,
        service: str,
        region: str,
        instance_type: str,
        operating_system: str = "Linux",
        tenancy: str = "Shared",
        purchase_option: str = "on_demand",
        spot_price_multiplier: Decimal | str | None = None,
        availability_zone: str | None = None,
    ) -> float:
        """Get the hourly price for an instance type.

        Args:
            service: The AWS service name (e.g., "ec2").
            region: The AWS region (e.g., "us-east-1").
            instance_type: The instance type (e.g., "m5.large").
            operating_system: The instance's operating system ("Linux",
                "Windows", "RHEL" or "SUSE"). Defaults to "Linux".
            tenancy: The instance's tenancy ("Shared", "Dedicated" or
                "Host"). Defaults to "Shared"; Host is not priced per
                instance.
            purchase_option: ``"on_demand"`` (default) or ``"spot"``.
            spot_price_multiplier: The day's Spot multiplier; required for Spot.
            availability_zone: The instance's Availability Zone, used for the
                Spot operation code.

        Returns:
            The hourly price in USD. A missing platform premium falls back to
            the Linux/Shared rate and is recorded as a pricing fallback.
            Returns DEFAULT_HOURLY_PRICE (0.10) if the instance type is not
            found in the pricing data.
        """
        return _sum_line_items(
            self.price_ec2(
                service=service,
                region=region,
                instance_type=instance_type,
                operating_system=operating_system,
                tenancy=tenancy,
                purchase_option=purchase_option,
                spot_price_multiplier=spot_price_multiplier,
                availability_zone=availability_zone,
            )
        )

    def has_region(self, region: str) -> bool:
        """Check whether any service has pricing data for a region.

        Args:
            region: The AWS region to check (e.g., "us-west-2").

        Returns:
            True if at least one service carries pricing for the region.
            Callers use this to detect regions that would otherwise fall back
            to DEFAULT_HOURLY_PRICE without any cost being obviously wrong.
        """
        services = self.pricing_data.get("services", {})
        return any(region in service_data for service_data in services.values())

    def get_instance_types(self, service: str, region: str) -> list[str]:
        """Get a list of available instance types for a service and region.

        Args:
            service: The AWS service name (e.g., "ec2").
            region: The AWS region (e.g., "us-east-1").

        Returns:
            A list of instance type names available in the pricing data.
        """
        try:
            services = self.pricing_data.get("services", {})
            service_data = services.get(service, {})
            region_data = service_data.get(region, {})
            return list(region_data.keys())
        except (KeyError, TypeError, AttributeError):
            return []

    def price_lambda(
        self,
        memory_mb: int,
        region: str = "us-east-1",
        estimated_invocations_per_hour: int = 1000,
        avg_duration_ms: int = 100,
    ) -> list[LineItem]:
        """Get structured line items for a Lambda function.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(
            self._price_lambda_cache(
                memory_mb,
                region,
                estimated_invocations_per_hour,
                avg_duration_ms,
            )
        )

    def _price_lambda_uncached(
        self,
        memory_mb: int,
        region: str = "us-east-1",
        estimated_invocations_per_hour: int = 1000,
        avg_duration_ms: int = 100,
    ) -> list[LineItem]:
        """Get structured line items for a Lambda function.

        Calculates Lambda cost decomposed into 2 components:
        - Requests: per-request rate, quantity = invocations per hour
        - Duration: per-GB-second rate, quantity = GB-seconds per hour

        Args:
            memory_mb: Memory allocated to the function in MB (128-10240).
            region: AWS region (defaults to "us-east-1").
            estimated_invocations_per_hour: Estimated number of invocations per hour.
            avg_duration_ms: Average duration per invocation in milliseconds.

        Returns:
            List of LineItem objects for this Lambda function (2 line items).
        """
        product_attributes = {
            "region": region,
            "memory_mb": str(memory_mb),
            "service": "lambda",
        }

        try:
            request_price = float(
                self._lookup(
                    "lambda", region, "pricing", "request_price_per_request", default=0.0000002
                )
            )
            duration_price = float(
                self._lookup(
                    "lambda",
                    region,
                    "pricing",
                    "duration_price_per_gb_second",
                    default=0.0000166667,
                )
            )

            # Convert memory to GB and duration to seconds
            memory_gb = memory_mb / 1024.0
            duration_seconds = avg_duration_ms / 1000.0
            gb_seconds_per_hour = memory_gb * duration_seconds * estimated_invocations_per_hour

            logger.debug(
                "Lambda hourly cost for %dMB: requests=%d @ $%.10f, duration=%.6f GB-s @ $%.10f",
                memory_mb,
                estimated_invocations_per_hour,
                request_price,
                gb_seconds_per_hour,
                duration_price,
            )

            return [
                LineItem(
                    usage_type=regional("Request", region),
                    operation="Invoke",
                    unit="Requests",
                    quantity=Decimal(str(estimated_invocations_per_hour)),
                    rate=Decimal(str(request_price)),
                    product_attributes=product_attributes,
                ),
                LineItem(
                    usage_type=regional("Lambda-GB-Second", region),
                    operation="Invoke",
                    unit="Lambda-GB-Second",
                    quantity=Decimal(str(gb_seconds_per_hour)),
                    rate=Decimal(str(duration_price)),
                    product_attributes=product_attributes,
                ),
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating Lambda price for %dMB in %s: %s. Using base rate.",
                memory_mb,
                region,
                e,
            )
            base_rate = self._get_lambda_base_hourly_rate(memory_mb, region)
            self._record_fallback(
                "lambda",
                region,
                "pricing.request_price_per_request",
                base_rate,
                reason=f"invalid value: {e}",
            )

        return [
            LineItem(
                usage_type=regional("Request", region),
                operation="Invoke",
                unit="Requests",
                quantity=Decimal("0"),
                rate=Decimal("0"),
                product_attributes=product_attributes,
            ),
            LineItem(
                usage_type=regional("Lambda-GB-Second", region),
                operation="Invoke",
                unit="Lambda-GB-Second",
                quantity=Decimal("1"),
                rate=Decimal(str(base_rate)),
                product_attributes=product_attributes,
            ),
        ]

    def get_lambda_hourly_price(
        self,
        memory_mb: int,
        region: str = "us-east-1",
        estimated_invocations_per_hour: int = 1000,
        avg_duration_ms: int = 100,
    ) -> float:
        """Get the estimated hourly price for a Lambda function."""
        return _sum_line_items(
            self.price_lambda(
                memory_mb=memory_mb,
                region=region,
                estimated_invocations_per_hour=estimated_invocations_per_hour,
                avg_duration_ms=avg_duration_ms,
            )
        )

    def _lambda_cost_coefficients(
        self,
        memory_mb: int,
        region: str,
        avg_duration_ms: int,
    ) -> tuple[Decimal, Decimal, float, float]:
        """Return Lambda's two Decimal rates and the float factors of GB-seconds/hour.

        Resolved through the same lookups and defaults :meth:`_price_lambda_uncached`
        uses, so a caller can price a new invocation rate without rebuilding two
        ``LineItem`` objects per demand change.
        """
        request_price = float(
            self._lookup(
                "lambda", region, "pricing", "request_price_per_request", default=0.0000002
            )
        )
        duration_price = float(
            self._lookup(
                "lambda",
                region,
                "pricing",
                "duration_price_per_gb_second",
                default=0.0000166667,
            )
        )
        return (
            Decimal(str(request_price)),
            Decimal(str(duration_price)),
            memory_mb / 1024.0,
            avg_duration_ms / 1000.0,
        )

    def _lambda_hourly_price_uncached(
        self,
        memory_mb: int,
        region: str,
        estimated_invocations_per_hour: int,
        avg_duration_ms: int,
    ) -> float:
        """Compute Lambda's hourly price directly; bit-identical to ``get_lambda_hourly_price``.

        Matches :meth:`_price_lambda_uncached`'s sequential float multiply for
        ``gb_seconds_per_hour`` and :func:`_sum_line_items`'s Decimal addition order,
        including the same ``Decimal(str(...))`` conversions. Falls back to the
        line-item path on any pricing lookup/conversion error so fallback recording
        matches too.
        """
        try:
            request_rate, duration_rate, memory_gb, duration_seconds = (
                self._lambda_coefficients_cache(memory_mb, region, avg_duration_ms)
            )
            gb_seconds_per_hour = memory_gb * duration_seconds * estimated_invocations_per_hour
            total = (
                Decimal("0")
                + Decimal(str(estimated_invocations_per_hour)) * request_rate
                + Decimal(str(gb_seconds_per_hour)) * duration_rate
            )
            return float(total)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return self.get_lambda_hourly_price(
                memory_mb=memory_mb,
                region=region,
                estimated_invocations_per_hour=estimated_invocations_per_hour,
                avg_duration_ms=avg_duration_ms,
            )

    def get_lambda_hourly_price_cached(
        self,
        memory_mb: int,
        region: str,
        estimated_invocations_per_hour: int,
        avg_duration_ms: int,
    ) -> float:
        """Memoized :meth:`get_lambda_hourly_price` for repeated demand changes."""
        return self._lambda_hourly_price_cache(
            memory_mb, region, estimated_invocations_per_hour, avg_duration_ms
        )

    def _get_lambda_base_hourly_rate(self, memory_mb: int, region: str) -> float:
        """Get the base hourly rate for a Lambda function by memory size.

        Uses predefined base rates for common memory configurations.
        Interpolates for non-standard sizes.

        Args:
            memory_mb: Memory allocated to the function in MB.
            region: AWS region.

        Returns:
            Base hourly rate in USD.
        """
        try:
            found, _reason, base_rates = self._traverse("lambda", region, "base_hourly_rates")
            base_rates = base_rates if found and isinstance(base_rates, dict) else {}

            # Try exact match first
            memory_str = str(memory_mb)
            if memory_str in base_rates:
                return float(
                    self._lookup(
                        "lambda",
                        region,
                        "base_hourly_rates",
                        memory_str,
                        "hourly_price",
                        default=0.0075,
                    )
                )

            # Interpolate based on memory size
            # Base rate scales linearly with memory: $0.0075/hr per 128MB
            return (memory_mb / 128.0) * 0.0075

        except (KeyError, TypeError, ValueError) as e:
            # Default fallback: $0.0075/hr per 128MB
            fallback_price = (memory_mb / 128.0) * 0.0075
            self._record_fallback(
                "lambda",
                region,
                f"base_hourly_rates.{memory_mb}.hourly_price",
                fallback_price,
                reason=f"invalid value: {e}",
            )
            return fallback_price

    def price_dynamodb(
        self,
        billing_mode: str,
        read_capacity_units: int | None = None,
        write_capacity_units: int | None = None,
        storage_gb: float = 1.0,
        region: str = "us-east-1",
        table_class: str = "STANDARD",
    ) -> list[LineItem]:
        """Get structured line items for a DynamoDB table.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(
            self._price_dynamodb_cache(
                billing_mode,
                read_capacity_units,
                write_capacity_units,
                storage_gb,
                region,
                table_class,
            )
        )

    def _price_dynamodb_uncached(
        self,
        billing_mode: str,
        read_capacity_units: int | None = None,
        write_capacity_units: int | None = None,
        storage_gb: float = 1.0,
        region: str = "us-east-1",
        table_class: str = "STANDARD",
    ) -> list[LineItem]:
        """Get structured line items for a DynamoDB table.

        Calculates DynamoDB cost decomposed into:
        - PROVISIONED: read-capacity, write-capacity, and storage line items.
        - PAY_PER_REQUEST: on-demand read-request, write-request, and storage
          line items. CURGen tracks no separate request volume, so the
          resource's ``read_capacity_units`` / ``write_capacity_units`` inputs
          are interpreted as request units per hour in on-demand mode.

        A ``STANDARD_IA`` table has its own rates, and AWS puts ``IA-`` in front
        of each usage type. Operations and pricing units are the same as for a
        ``STANDARD`` table.
        """
        HOURS_PER_MONTH = Decimal("730")
        infrequent_access = table_class == "STANDARD_IA"
        provisioned = billing_mode == "PROVISIONED"
        read_units = Decimal(str(read_capacity_units or 5))
        write_units = Decimal(str(write_capacity_units or 5))
        product_attributes = {
            "region": region,
            "billing_mode": billing_mode,
            "service": "dynamodb",
        }
        if infrequent_access:
            # The FOCUS SkuId is built from these; without it both classes share one.
            product_attributes["table_class"] = table_class

        def line_items(
            read_rate: Decimal, write_rate: Decimal, storage_rate: Decimal, *, capacity: bool
        ) -> list[LineItem]:
            prefix = "IA-" if infrequent_access else ""
            read_unit, write_unit, operation = (
                ("ReadCapacityUnit-Hrs", "WriteCapacityUnit-Hrs", "CommittedThroughput")
                if capacity
                else ("ReadRequestUnits", "WriteRequestUnits", "PayPerRequestThroughput")
            )
            throughput = [
                LineItem(
                    usage_type=regional(f"{prefix}{unit}", region),
                    operation=operation,
                    unit=unit,
                    quantity=quantity,
                    rate=rate,
                    product_attributes=product_attributes,
                )
                for unit, quantity, rate in (
                    (read_unit, read_units, read_rate),
                    (write_unit, write_units, write_rate),
                )
            ]
            return [
                *throughput,
                LineItem(
                    usage_type=regional(f"{prefix}TimedStorage-ByteHrs", region),
                    operation="StandardStorage",
                    unit="GB-Mo",
                    quantity=Decimal(str(storage_gb)) / HOURS_PER_MONTH,
                    rate=storage_rate,
                    product_attributes=product_attributes,
                    # S3 and CloudWatch Logs share this usage type; DynamoDB is
                    # table storage, not object or log storage.
                    meter="Storage",
                ),
            ]

        # The defaults are the us-east-1 rates.
        try:
            if infrequent_access:
                storage_rate = _decimal_rate(
                    self._lookup(
                        "dynamodb",
                        region,
                        "standard_ia",
                        "storage",
                        "gb_month_price",
                        default=0.1,
                    )
                )
            else:
                storage_rate = (
                    _decimal_rate(
                        self._lookup("dynamodb", region, "storage", "gb_per_hour", default=0.000342)
                    )
                    * HOURS_PER_MONTH
                )

            if provisioned and infrequent_access:
                write_rate = self._lookup(
                    "dynamodb",
                    region,
                    "standard_ia",
                    "provisioned",
                    "write_capacity_unit_per_hour",
                    default=0.00081,
                )
                read_rate = self._lookup(
                    "dynamodb",
                    region,
                    "standard_ia",
                    "provisioned",
                    "read_capacity_unit_per_hour",
                    default=0.00016,
                )
            elif provisioned:
                write_rate = self._lookup(
                    "dynamodb",
                    region,
                    "provisioned",
                    "write_capacity_unit_per_hour",
                    default=0.00065,
                )
                read_rate = self._lookup(
                    "dynamodb",
                    region,
                    "provisioned",
                    "read_capacity_unit_per_hour",
                    default=0.00013,
                )
            elif infrequent_access:
                read_rate = self._lookup(
                    "dynamodb",
                    region,
                    "standard_ia",
                    "on_demand",
                    "read_request_per_million",
                    default=0.155,
                )
                write_rate = self._lookup(
                    "dynamodb",
                    region,
                    "standard_ia",
                    "on_demand",
                    "write_request_per_million",
                    default=0.78,
                )
            else:
                read_rate = self._lookup(
                    "dynamodb", region, "on_demand", "read_request_per_million", default=0.125
                )
                write_rate = self._lookup(
                    "dynamodb", region, "on_demand", "write_request_per_million", default=0.625
                )

            # Request rates are quoted per million.
            scale = Decimal(1) if provisioned else Decimal(1_000_000)
            items = line_items(
                _decimal_rate(read_rate) / scale,
                _decimal_rate(write_rate) / scale,
                storage_rate,
                capacity=provisioned,
            )
            logger.debug(
                "DynamoDB hourly cost in %s: %s=%s @ $%s, %s=%s @ $%s, "
                "storage=%.2fGB @ $%s per GB-month",
                region,
                items[0].usage_type,
                read_units,
                items[0].rate,
                items[1].usage_type,
                write_units,
                items[1].rate,
                storage_gb,
                storage_rate,
            )
            return items

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating DynamoDB price for %s mode in %s: %s. Using default.",
                billing_mode,
                region,
                e,
            )
            if infrequent_access:
                self._record_fallback(
                    "dynamodb",
                    region,
                    "standard_ia.storage.gb_month_price",
                    0.1,
                    reason=f"invalid value: {e}",
                )
                return line_items(
                    Decimal("0.00016"), Decimal("0.00081"), Decimal("0.1"), capacity=True
                )
            self._record_fallback(
                "dynamodb",
                region,
                "storage.gb_per_hour",
                0.000342,
                reason=f"invalid value: {e}",
            )
            return line_items(
                Decimal("0.00013"),
                Decimal("0.00065"),
                Decimal("0.000342") * HOURS_PER_MONTH,
                capacity=True,
            )

    def get_dynamodb_hourly_price(
        self,
        billing_mode: str,
        read_capacity_units: int | None = None,
        write_capacity_units: int | None = None,
        storage_gb: float = 1.0,
        region: str = "us-east-1",
        table_class: str = "STANDARD",
    ) -> float:
        """Get the hourly price for a DynamoDB table."""
        return _sum_line_items(
            self.price_dynamodb(
                billing_mode=billing_mode,
                read_capacity_units=read_capacity_units,
                write_capacity_units=write_capacity_units,
                storage_gb=storage_gb,
                region=region,
                table_class=table_class,
            )
        )

    def price_ebs_snapshot(
        self,
        standard_gb: float,
        archive_gb: float = 0.0,
        retrieval_gb: float = 0.0,
        early_delete_gb_hours: float = 0.0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for one hour of an EBS snapshot.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            standard_gb: GB stored in the standard tier.
            archive_gb: GB stored in the archive tier.
            retrieval_gb: GB restored from the archive tier in this hour.
            early_delete_gb_hours: GB-hours of the archive tier's minimum storage period
                left when the snapshot left the tier in this hour.
            region: AWS region of the snapshot.

        Returns:
            One line item for each charge that applies. A rate missing from the pricing
            data is zero and recorded as a pricing fallback.
        """
        return list(
            self._price_ebs_snapshot_cache(
                standard_gb, archive_gb, retrieval_gb, early_delete_gb_hours, region
            )
        )

    def _price_ebs_snapshot_uncached(
        self,
        standard_gb: float,
        archive_gb: float,
        retrieval_gb: float,
        early_delete_gb_hours: float,
        region: str,
    ) -> list[LineItem]:
        """Price the charges :meth:`price_ebs_snapshot` describes."""
        items: list[LineItem] = []

        def bill(component: str, meter: str, quantity: Decimal, rate: float) -> None:
            usage_type, operation, unit = usage_types.EBS_SNAPSHOT_CHARGES[component]
            items.append(
                LineItem(
                    usage_type=usage_types.regional(usage_type, region),
                    operation=operation,
                    unit=unit,
                    quantity=quantity,
                    rate=Decimal(str(rate)),
                    product_attributes={"region": region, "service": "ebs"},
                    meter=meter,
                )
            )

        hours_per_month = Decimal("730")
        if standard_gb > 0:
            rate = self._lookup(
                "ebs", region, "snapshot", "standard", "gb_month_price", default=0.0
            )
            quantity = Decimal(str(standard_gb)) / hours_per_month
            bill("standard", "EBS Snapshot Storage", quantity, rate)
        if archive_gb > 0:
            rate = self._lookup("ebs", region, "snapshot", "archive", "gb_month_price", default=0.0)
            quantity = Decimal(str(archive_gb)) / hours_per_month
            bill("archive", "EBS Snapshot Archive Storage", quantity, rate)
        if retrieval_gb > 0:
            rate = self._lookup(
                "ebs", region, "snapshot", "archive", "retrieval_price_per_gb", default=0.0
            )
            quantity = Decimal(str(retrieval_gb))
            bill("retrieval", "EBS Snapshot Archive Retrieval", quantity, rate)
        if early_delete_gb_hours > 0:
            rate = self._lookup(
                "ebs", region, "snapshot", "archive", "early_delete_gb_month_price", default=0.0
            )
            quantity = (
                Decimal(str(early_delete_gb_hours))
                / usage_types.EBS_SNAPSHOT_EARLY_DELETE_MONTH_HOURS
            )
            bill("early_delete", "EBS Snapshot Archive Early Delete", quantity, rate)
        return items

    def price_ebs(
        self,
        volume_type: str,
        size_gb: int,
        iops: int | None = None,
        throughput: int | None = None,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an EBS volume.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_ebs_cache(volume_type, size_gb, iops, throughput, region))

    def _price_ebs_uncached(
        self,
        volume_type: str,
        size_gb: int,
        iops: int | None = None,
        throughput: int | None = None,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an EBS volume.

        Calculates EBS cost decomposed into 3 components (always emitted,
        with zero quantity/rate where not applicable to the volume type):
        - Storage: monthly GB rate converted to hourly
        - Provisioned IOPS above baseline (gp3) or total provisioned IOPS (io1/io2)
        - Provisioned throughput above baseline (gp3 only)
        """
        HOURS_PER_MONTH = Decimal("730")
        product_attributes = {
            "volumeType": volume_type,
            "region": region,
            "service": "ebs",
        }
        # us-east-1 first-tier GB-month rates, used only when the region/key is absent.
        DEFAULT_GB_MONTH_PRICES: dict[str, float] = {
            "gp2": 0.10,
            "gp3": 0.08,
            "io1": 0.125,
            "io2": 0.125,
            "st1": 0.045,
            "sc1": 0.015,
        }
        default_gb_month_price = DEFAULT_GB_MONTH_PRICES.get(volume_type, 0.10)

        try:
            gb_month_price = float(
                self._lookup(
                    "ebs",
                    region,
                    volume_type,
                    "gb_month_price",
                    default=default_gb_month_price,
                )
            )

            effective_iops = 0
            iops_monthly_rate = 0.0
            if volume_type == "gp3" and iops is not None:
                baseline_iops = self._lookup(
                    "ebs", region, volume_type, "baseline_iops", default=3000
                )
                iops_monthly_rate = float(
                    self._lookup("ebs", region, volume_type, "iops_price_per_month", default=0.005)
                )
                effective_iops = max(0, iops - baseline_iops)
            elif volume_type in ("io1", "io2") and iops is not None:
                iops_monthly_rate = float(
                    self._lookup("ebs", region, volume_type, "iops_price_per_month", default=0.065)
                )
                effective_iops = iops

            effective_throughput = 0
            throughput_monthly_rate = 0.0
            if volume_type == "gp3" and throughput is not None:
                baseline_throughput = self._lookup(
                    "ebs", region, volume_type, "baseline_throughput_mbps", default=125
                )
                throughput_monthly_rate = float(
                    self._lookup(
                        "ebs",
                        region,
                        volume_type,
                        "throughput_price_per_mbps_month",
                        default=0.04,
                    )
                )
                effective_throughput = max(0, throughput - baseline_throughput)

            logger.debug(
                "EBS hourly cost for %s (%dGB): storage_rate=$%.6f/GB-mo, "
                "iops=%d @ $%.6f/mo, throughput=%d @ $%.6f/mo",
                volume_type,
                size_gb,
                gb_month_price,
                effective_iops,
                iops_monthly_rate,
                effective_throughput,
                throughput_monthly_rate,
            )

            return _billed_ebs_items(
                [
                    LineItem(
                        usage_type=ebs_volume(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="GB-Mo",
                        quantity=Decimal(str(size_gb)) / HOURS_PER_MONTH,
                        rate=Decimal(str(gb_month_price)),
                        product_attributes=product_attributes,
                    ),
                    LineItem(
                        usage_type=ebs_iops(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="IOPS-Mo",
                        quantity=Decimal(str(effective_iops)) / HOURS_PER_MONTH,
                        rate=Decimal(str(iops_monthly_rate)),
                        product_attributes=product_attributes,
                    ),
                    LineItem(
                        usage_type=ebs_throughput(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="GiBps-mo",
                        quantity=Decimal(str(effective_throughput))
                        / Decimal("1024")
                        / HOURS_PER_MONTH,
                        rate=Decimal(str(throughput_monthly_rate)) * Decimal("1024"),
                        product_attributes=product_attributes,
                    ),
                ],
                volume_type,
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating EBS price for %s (%dGB) in %s: %s. Using default.",
                volume_type,
                size_gb,
                region,
                e,
            )
            self._record_fallback(
                "ebs",
                region,
                f"{volume_type}.gb_month_price",
                default_gb_month_price,
                reason=f"invalid value: {e}",
            )
            return _billed_ebs_items(
                [
                    LineItem(
                        usage_type=ebs_volume(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="GB-Mo",
                        quantity=Decimal(str(size_gb)) / HOURS_PER_MONTH,
                        rate=Decimal(str(default_gb_month_price)),
                        product_attributes=product_attributes,
                    ),
                    LineItem(
                        usage_type=ebs_iops(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="IOPS-Mo",
                        quantity=Decimal("0"),
                        rate=Decimal("0"),
                        product_attributes=product_attributes,
                    ),
                    LineItem(
                        usage_type=ebs_throughput(volume_type, region),
                        operation=ebs_operation(volume_type),
                        unit="GiBps-mo",
                        quantity=Decimal("0"),
                        rate=Decimal("0"),
                        product_attributes=product_attributes,
                    ),
                ],
                volume_type,
            )

    def get_ebs_hourly_price(
        self,
        volume_type: str,
        size_gb: int,
        iops: int | None = None,
        throughput: int | None = None,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an EBS volume."""
        return _sum_line_items(
            self.price_ebs(
                volume_type=volume_type,
                size_gb=size_gb,
                iops=iops,
                throughput=throughput,
                region=region,
            )
        )

    def price_elb(
        self,
        lb_type: str,
        region: str = "us-east-1",
        lcu_hours: float = 0.0,
    ) -> list[LineItem]:
        """Get structured line items for an Elastic Load Balancer.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_elb_cache(lb_type, region, lcu_hours))

    # Per-lb_type name for the LCU rate field in aws_pricing.json: ALB bills
    # LCU-hours, NLB bills NLCU-hours, GLB bills GLCU-hours.
    _LCU_PRICE_KEYS: dict[str, str] = {
        "application": "lcu_hour_price",
        "network": "nlcu_hour_price",
        "gateway": "glcu_hour_price",
    }
    _LCU_USAGE_TYPES: dict[str, str] = {
        "application": "LCUUsage",
        "network": "LCUUsage",
        "gateway": "LCUUsage",
    }

    def _price_elb_uncached(
        self,
        lb_type: str,
        region: str = "us-east-1",
        lcu_hours: float = 0.0,
    ) -> list[LineItem]:
        """Get structured line items for an Elastic Load Balancer.

        Calculates ELB cost based on:
        - Fixed hourly charge, by load balancer type.
        - Usage charge: per LCU-hour consumed (ALB/NLB/GLB each bill a
          differently-named capacity unit, but the pricing shape is the same).
        """
        DEFAULT_PRICES: dict[str, float] = {
            "application": 0.0225,
            "network": 0.0225,
            "gateway": 0.0125,
        }
        DEFAULT_LCU_PRICES: dict[str, float] = {
            "application": 0.008,
            "network": 0.006,
            "gateway": 0.004,
        }

        try:
            default_price = DEFAULT_PRICES.get(lb_type, 0.0225)
            price = float(
                self._lookup("elb", region, lb_type, "hourly_price", default=default_price)
            )

            lcu_price_key = self._LCU_PRICE_KEYS.get(lb_type, "lcu_hour_price")
            default_lcu_price = DEFAULT_LCU_PRICES.get(lb_type, 0.008)
            lcu_price = float(
                self._lookup("elb", region, lb_type, lcu_price_key, default=default_lcu_price)
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error looking up ELB price for %s in %s: %s. Using default.",
                lb_type,
                region,
                e,
            )
            price = DEFAULT_PRICES.get(lb_type, 0.0225)
            lcu_price = DEFAULT_LCU_PRICES.get(lb_type, 0.008)
            self._record_fallback("elb", region, f"{lb_type}.hourly_price", price)

        lcu_usage_type = self._LCU_USAGE_TYPES.get(lb_type, "LCUUsage")

        return [
            LineItem(
                usage_type=regional("LoadBalancerUsage", region),
                operation=elb_operation(lb_type),
                unit="Hrs",
                quantity=Decimal("1"),
                rate=Decimal(str(price)),
                product_attributes={"loadBalancerType": lb_type, "region": region},
            ),
            LineItem(
                usage_type=regional(lcu_usage_type, region),
                operation=elb_operation(lb_type),
                unit="LCU-Hrs",
                quantity=Decimal(str(lcu_hours)),
                rate=Decimal(str(lcu_price)),
                product_attributes={"loadBalancerType": lb_type, "region": region},
            ),
        ]

    def get_elb_hourly_price(
        self,
        lb_type: str,
        region: str = "us-east-1",
        lcu_hours: float = 0.0,
    ) -> float:
        """Get the hourly price for an Elastic Load Balancer."""
        return _sum_line_items(self.price_elb(lb_type=lb_type, region=region, lcu_hours=lcu_hours))

    def price_eks_cluster(
        self,
        region: str = "us-east-1",
        extended_support: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an EKS cluster control plane.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_eks_cluster_cache(region, extended_support))

    def _price_eks_cluster_uncached(
        self,
        region: str = "us-east-1",
        extended_support: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an EKS cluster control plane.

        The standard cluster hour always bills. With ``extended_support``, AWS
        adds a separate ``AmazonEKS-Hours:extendedSupport`` surcharge line on
        top of it, both prefixed with the region code including ``USE1`` in
        us-east-1.
        """
        DEFAULT_CLUSTER_PRICE = 0.10

        try:
            price = float(
                self._lookup(
                    "eks", region, "cluster", "hourly_price", default=DEFAULT_CLUSTER_PRICE
                )
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error looking up EKS cluster price in %s: %s. Using default.",
                region,
                e,
            )
            self._record_fallback("eks", region, "cluster.hourly_price", DEFAULT_CLUSTER_PRICE)
            price = DEFAULT_CLUSTER_PRICE

        items = _single_line_item(
            usage_type=always_short("AmazonEKS-Hours:perCluster", region),
            operation="CreateOperation",
            price=price,
            unit="Hours",
            product_attributes={"region": region},
        )

        if extended_support:
            found, reason, node = self._traverse_root(
                "global", "eks", "cluster", "extended_support_hourly_price"
            )
            extended_price = DEFAULT_EKS_EXTENDED_SUPPORT_HOURLY_PRICE
            valid = False
            if found and node is not None:
                try:
                    candidate = float(node)
                except (TypeError, ValueError) as e:
                    reason = f"invalid value: {e}"
                else:
                    if candidate > 0:
                        extended_price = candidate
                        valid = True
                    else:
                        reason = f"invalid value: {node!r}"
            if not valid:
                self._record_fallback(
                    "global",
                    "*",
                    "eks.cluster.extended_support_hourly_price",
                    DEFAULT_EKS_EXTENDED_SUPPORT_HOURLY_PRICE,
                    reason=reason,
                )
            items.append(
                LineItem(
                    usage_type=always_short("AmazonEKS-Hours:extendedSupport", region),
                    operation="ExtendedSupport",
                    unit="Hours",
                    quantity=Decimal("1"),
                    rate=Decimal(str(extended_price)),
                    product_attributes={"region": region},
                )
            )

        return items

    def get_eks_cluster_hourly_price(
        self,
        region: str = "us-east-1",
        extended_support: bool = False,
    ) -> float:
        """Get the hourly price for an EKS cluster control plane."""
        return _sum_line_items(
            self.price_eks_cluster(region=region, extended_support=extended_support)
        )

    def price_eks_nodegroup(
        self,
        instance_types: list[str],
        desired_size: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an EKS node group.

        instance_types is unhashable, so this lookup uses an explicit dict
        memo keyed on the order-preserving tuple form of the list (node
        order matters: the first type prices the remainder nodes). Every
        call returns a defensive copy of the cached list.
        """
        key = (tuple(instance_types), desired_size, region)
        cached = self._eks_nodegroup_memo.get(key)
        if cached is None:
            cached = self._price_eks_nodegroup_uncached(list(instance_types), desired_size, region)
            self._eks_nodegroup_memo[key] = cached
        return list(cached)

    def _price_eks_nodegroup_uncached(
        self,
        instance_types: list[str],
        desired_size: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an EKS node group.

        Node groups are EC2 instances managed by EKS, so they price from the
        ``ec2`` offer. The artifact deliberately carries no ``eks.nodegroup``
        data; reading it would create a second, drift-prone copy of EC2 rates.
        ``desired_size`` is split evenly across ``instance_types`` with the
        remainder on the first type; billed nodes total ``desired_size``, and a
        type with zero nodes emits no line item.
        """
        try:
            items: list[LineItem] = []
            total_cost = 0.0
            node_counts = nodes_per_instance_type(len(instance_types), desired_size)
            for instance_type, node_count in zip(instance_types, node_counts, strict=True):
                if node_count == 0:
                    continue
                rate = self.get_hourly_price("ec2", region, instance_type)
                total_cost += rate * node_count
                items.append(
                    LineItem(
                        usage_type=regional(f"BoxUsage:{instance_type}", region),
                        operation="RunInstances",
                        unit="Hrs",
                        quantity=Decimal(node_count),
                        rate=Decimal(str(rate)),
                        # The same attributes as price_ec2, so FOCUS gives a node the SKU
                        # of the instance it is.
                        product_attributes={
                            "instanceType": instance_type,
                            "region": region,
                            "service": "ec2",
                        },
                    )
                )

            logger.debug(
                "EKS node group hourly cost for %d nodes with types %s: $%.4f",
                desired_size,
                instance_types,
                total_cost,
            )
            return items

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating EKS node group price in %s: %s. Using default.",
                region,
                e,
            )
            default_price = 0.0416 * desired_size
            self._record_fallback(
                "eks",
                region,
                f"nodegroup.instance_types.{','.join(instance_types)}",
                default_price,
                reason=f"invalid value: {e}",
            )
            return _single_line_item(
                usage_type=regional("BoxUsage", region),
                operation="RunInstances",
                price=default_price,
                product_attributes={"region": region, "desired_size": str(desired_size)},
            )

    def get_eks_nodegroup_hourly_price(
        self,
        instance_types: list[str],
        desired_size: int,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an EKS node group."""
        return _sum_line_items(
            self.price_eks_nodegroup(
                instance_types=instance_types,
                desired_size=desired_size,
                region=region,
            )
        )

    def price_ecs_fargate(
        self,
        cpu: str,
        memory: str,
        region: str = "us-east-1",
        spot: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an ECS Fargate task.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_ecs_fargate_cache(cpu, memory, region, spot))

    def _price_ecs_fargate_uncached(
        self,
        cpu: str,
        memory: str,
        region: str = "us-east-1",
        spot: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an ECS Fargate task."""
        DEFAULT_CPU_RATE = 0.04048
        DEFAULT_MEMORY_RATE = 0.004445
        DEFAULT_SPOT_CPU_RATE = 0.012144
        DEFAULT_SPOT_MEMORY_RATE = 0.0013335

        try:
            pricing_key = "fargate_spot" if spot else "fargate"

            cpu_rate = self._lookup(
                "ecs",
                region,
                pricing_key,
                "cpu_per_vcpu_hour",
                default=DEFAULT_SPOT_CPU_RATE if spot else DEFAULT_CPU_RATE,
            )
            memory_rate = self._lookup(
                "ecs",
                region,
                pricing_key,
                "memory_per_gb_hour",
                default=DEFAULT_SPOT_MEMORY_RATE if spot else DEFAULT_MEMORY_RATE,
            )

            vcpu = int(cpu) / 1024.0
            memory_gb = int(memory) / 1024.0

            cpu_cost = vcpu * float(cpu_rate)
            memory_cost = memory_gb * float(memory_rate)
            total_cost = cpu_cost + memory_cost

            logger.debug(
                "ECS Fargate%s hourly cost for %s CPU, %s MB memory: "
                "cpu=$%.6f, memory=$%.6f, total=$%.6f",
                " Spot" if spot else "",
                cpu,
                memory,
                cpu_cost,
                memory_cost,
                total_cost,
            )
            return _ecs_fargate_line_items(
                vcpu=vcpu,
                cpu_rate=float(cpu_rate),
                memory_gb=memory_gb,
                memory_rate=float(memory_rate),
                cpu=cpu,
                memory=memory,
                region=region,
                spot=spot,
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating ECS Fargate price in %s: %s. Using default.",
                region,
                e,
            )
            vcpu = int(cpu) / 1024.0 if cpu.isdigit() else 0.25
            memory_gb = int(memory) / 1024.0 if memory.isdigit() else 0.5

            fallback_cpu_rate = DEFAULT_SPOT_CPU_RATE if spot else DEFAULT_CPU_RATE
            fallback_memory_rate = DEFAULT_SPOT_MEMORY_RATE if spot else DEFAULT_MEMORY_RATE
            pricing_key = "fargate_spot" if spot else "fargate"
            self._record_fallback(
                "ecs",
                region,
                f"{pricing_key}.cpu_per_vcpu_hour",
                fallback_cpu_rate,
                reason=f"invalid value: {e}",
            )
            return _ecs_fargate_line_items(
                vcpu=vcpu,
                cpu_rate=fallback_cpu_rate,
                memory_gb=memory_gb,
                memory_rate=fallback_memory_rate,
                cpu=cpu,
                memory=memory,
                region=region,
                spot=spot,
            )

    def get_ecs_fargate_hourly_price(
        self,
        cpu: str,
        memory: str,
        region: str = "us-east-1",
        spot: bool = False,
    ) -> float:
        """Get the hourly price for an ECS Fargate task."""
        return _sum_line_items(
            self.price_ecs_fargate(cpu=cpu, memory=memory, region=region, spot=spot)
        )

    def price_ecs_service(
        self,
        cpu: str,
        memory: str,
        desired_count: int,
        launch_type: str = "FARGATE",
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an ECS service.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_ecs_service_cache(cpu, memory, desired_count, launch_type, region))

    def _price_ecs_service_uncached(
        self,
        cpu: str,
        memory: str,
        desired_count: int,
        launch_type: str = "FARGATE",
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an ECS service."""
        if launch_type == "FARGATE":
            task_items = self.price_ecs_fargate(cpu, memory, region, spot=False)
        elif launch_type == "FARGATE_SPOT":
            task_items = self.price_ecs_fargate(cpu, memory, region, spot=True)
        else:
            # EC2 launch type has no ECS charge: AWS bills the container
            # instances as EC2 and emits no ECS line. AWS has no service-level
            # ECS usage type either, so there is nothing to emit here.
            return []

        return [
            LineItem(
                usage_type=item.usage_type,
                operation=item.operation,
                unit=item.unit,
                quantity=item.quantity * desired_count,
                rate=item.rate,
                product_attributes=item.product_attributes,
                meter=item.meter,
            )
            for item in task_items
        ]

    def get_ecs_service_hourly_price(
        self,
        cpu: str,
        memory: str,
        desired_count: int,
        launch_type: str = "FARGATE",
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an ECS service."""
        return _sum_line_items(
            self.price_ecs_service(
                cpu=cpu,
                memory=memory,
                desired_count=desired_count,
                launch_type=launch_type,
                region=region,
            )
        )

    def price_opensearch(
        self,
        instance_type: str,
        instance_count: int,
        ebs_volume_size: int,
        region: str = "us-east-1",
        ebs_volume_type: str = "gp3",
        dedicated_master_enabled: bool = False,
        dedicated_master_type: str | None = None,
        dedicated_master_count: int = 0,
    ) -> list[LineItem]:
        """Get structured line items for an OpenSearch domain.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(
            self._price_opensearch_cache(
                instance_type,
                instance_count,
                ebs_volume_size,
                region,
                ebs_volume_type,
                dedicated_master_enabled,
                dedicated_master_type,
                dedicated_master_count,
            )
        )

    def _price_opensearch_uncached(
        self,
        instance_type: str,
        instance_count: int,
        ebs_volume_size: int,
        region: str = "us-east-1",
        ebs_volume_type: str = "gp3",
        dedicated_master_enabled: bool = False,
        dedicated_master_type: str | None = None,
        dedicated_master_count: int = 0,
    ) -> list[LineItem]:
        """Get structured line items for an OpenSearch domain."""
        HOURS_PER_MONTH = Decimal("730")
        DEFAULT_INSTANCE_PRICE = 0.142

        try:
            instance_price = float(
                self._lookup(
                    "opensearch",
                    region,
                    "instance",
                    instance_type,
                    "hourly_price",
                    default=DEFAULT_INSTANCE_PRICE,
                )
            )

            storage_key = f"{ebs_volume_type}_gb_month"
            default_storage_rate = {"gp3_gb_month": 0.122, "gp2_gb_month": 0.135}.get(
                storage_key, 0.122
            )
            storage_monthly_rate = float(
                self._lookup(
                    "opensearch", region, "storage", storage_key, default=default_storage_rate
                )
            )
            total_storage_gb = ebs_volume_size * instance_count

            master_price = 0.0
            effective_master_count = 0
            if dedicated_master_enabled and dedicated_master_type and dedicated_master_count > 0:
                master_price = float(
                    self._lookup(
                        "opensearch",
                        region,
                        "instance",
                        dedicated_master_type,
                        "hourly_price",
                        default=DEFAULT_INSTANCE_PRICE,
                    )
                )
                effective_master_count = dedicated_master_count

            logger.debug(
                "OpenSearch hourly cost for %s x%d with %dGB storage: "
                "instance_price=$%.4f, storage_rate=$%.6f, master_price=$%.4f",
                instance_type,
                instance_count,
                ebs_volume_size,
                instance_price,
                storage_monthly_rate,
                master_price,
            )

            items = [
                LineItem(
                    usage_type=opensearch_instance(instance_type, region),
                    operation="ESDomain",
                    unit="Hrs",
                    quantity=Decimal(instance_count),
                    rate=Decimal(str(instance_price)),
                    product_attributes={"instanceType": instance_type, "region": region},
                ),
                LineItem(
                    usage_type=opensearch_storage(ebs_volume_type, region),
                    operation="ESDomain",
                    unit="GB-Mo",
                    quantity=Decimal(total_storage_gb) / HOURS_PER_MONTH,
                    rate=Decimal(str(storage_monthly_rate)),
                    product_attributes={"volumeType": ebs_volume_type, "region": region},
                ),
            ]
            masters = self._opensearch_master_items(
                dedicated_master_type, effective_master_count, master_price, region
            )
            if masters and masters[0].usage_type == items[0].usage_type:
                # Same node type as the data nodes: AWS reports one line, so
                # fold the masters into the data-node quantity.
                items[0] = replace(items[0], quantity=items[0].quantity + masters[0].quantity)
            else:
                items.extend(masters)
            return items

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating OpenSearch price for %s x%d in %s: %s. Using default.",
                instance_type,
                instance_count,
                region,
                e,
            )
            total_storage_gb = ebs_volume_size * instance_count
            self._record_fallback(
                "opensearch",
                region,
                f"instance.{instance_type}.hourly_price",
                DEFAULT_INSTANCE_PRICE,
                reason=f"invalid value: {e}",
            )
            return [
                LineItem(
                    usage_type=opensearch_instance(instance_type, region),
                    operation="ESDomain",
                    unit="Hrs",
                    quantity=Decimal(instance_count),
                    rate=Decimal(str(DEFAULT_INSTANCE_PRICE)),
                    product_attributes={"instanceType": instance_type, "region": region},
                ),
                LineItem(
                    usage_type=opensearch_storage(ebs_volume_type, region),
                    operation="ESDomain",
                    unit="GB-Mo",
                    quantity=Decimal(total_storage_gb) / HOURS_PER_MONTH,
                    rate=Decimal("0.122"),
                    product_attributes={"volumeType": ebs_volume_type, "region": region},
                ),
            ]

    @staticmethod
    def _opensearch_master_items(
        master_type: str | None, count: int, rate: float, region: str
    ) -> list[LineItem]:
        """Line items for dedicated master nodes, or none when the domain has no masters.

        AWS bills master nodes under the same ``ESInstance:<type>`` usage type as
        data nodes of that type, so there is no separate master usage type.
        """
        if not master_type or count <= 0:
            return []
        return [
            LineItem(
                usage_type=opensearch_instance(master_type, region),
                operation="ESDomain",
                unit="Hrs",
                quantity=Decimal(count),
                rate=Decimal(str(rate)),
                product_attributes={"instanceType": master_type, "region": region},
            )
        ]

    def get_opensearch_hourly_price(
        self,
        instance_type: str,
        instance_count: int,
        ebs_volume_size: int,
        region: str = "us-east-1",
        ebs_volume_type: str = "gp3",
        dedicated_master_enabled: bool = False,
        dedicated_master_type: str | None = None,
        dedicated_master_count: int = 0,
    ) -> float:
        """Get the hourly price for an OpenSearch domain."""
        return _sum_line_items(
            self.price_opensearch(
                instance_type=instance_type,
                instance_count=instance_count,
                ebs_volume_size=ebs_volume_size,
                region=region,
                ebs_volume_type=ebs_volume_type,
                dedicated_master_enabled=dedicated_master_enabled,
                dedicated_master_type=dedicated_master_type,
                dedicated_master_count=dedicated_master_count,
            )
        )

    def price_elasticache(
        self,
        node_type: str,
        engine: str,
        num_nodes: int = 1,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an ElastiCache cluster.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_elasticache_cache(node_type, engine, num_nodes, region))

    def _price_elasticache_uncached(
        self,
        node_type: str,
        engine: str,
        num_nodes: int = 1,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an ElastiCache cluster.

        Calculates ElastiCache cost based on:
        - Node type pricing: hourly rate per node * number of nodes
        - Engine type: Redis and Memcached have different pricing

        Pricing (us-east-1):
        - Redis cache.t3.micro: $0.017/hour
        - Redis cache.t3.small: $0.034/hour
        - Redis cache.t3.medium: $0.068/hour
        - Redis cache.m5.large: $0.156/hour
        - Redis cache.r5.large: $0.216/hour
        - Memcached cache.t3.micro: $0.017/hour
        - Memcached cache.t3.small: $0.034/hour
        - Memcached cache.m5.large: $0.156/hour

        Args:
            node_type: Instance type for cache nodes (e.g., 'cache.t3.micro').
            engine: Cache engine type ('redis' or 'memcached').
            num_nodes: Number of cache nodes in the cluster.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this ElastiCache cluster.
        """
        # Default node prices
        DEFAULT_PRICES: dict[str, dict[str, float]] = {
            "redis": {
                "cache.t3.micro": 0.017,
                "cache.t3.small": 0.034,
                "cache.t3.medium": 0.068,
                "cache.m5.large": 0.156,
                "cache.r5.large": 0.216,
            },
            "memcached": {
                "cache.t3.micro": 0.017,
                "cache.t3.small": 0.034,
                "cache.m5.large": 0.156,
            },
        }

        engine_defaults = DEFAULT_PRICES.get(engine, DEFAULT_PRICES["redis"])
        default_price = engine_defaults.get(node_type, 0.017)  # Default to t3.micro

        try:
            per_node_price = float(
                self._lookup(
                    "elasticache", region, engine, node_type, "hourly_price", default=default_price
                )
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error looking up ElastiCache price for %s %s in %s: %s. Using default.",
                engine,
                node_type,
                region,
                e,
            )
            self._record_fallback(
                "elasticache", region, f"{engine}.{node_type}.hourly_price", default_price
            )
            per_node_price = default_price

        logger.debug(
            "ElastiCache hourly cost for %s %s x%d: $%.4f",
            engine,
            node_type,
            num_nodes,
            per_node_price * num_nodes,
        )
        return [
            LineItem(
                usage_type=regional(f"NodeUsage:{node_type}", region),
                operation=elasticache_operation(engine),
                unit="Hrs",
                quantity=Decimal(num_nodes),
                rate=Decimal(str(per_node_price)),
                product_attributes={
                    "region": region,
                    "engine": engine,
                    "node_type": node_type,
                },
            )
        ]

    def get_elasticache_hourly_price(
        self,
        node_type: str,
        engine: str,
        num_nodes: int = 1,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an ElastiCache cluster."""
        return _sum_line_items(
            self.price_elasticache(
                node_type=node_type,
                engine=engine,
                num_nodes=num_nodes,
                region=region,
            )
        )

    def price_redshift(
        self,
        node_type: str,
        number_of_nodes: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a Redshift cluster.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_redshift_cache(node_type, number_of_nodes, region))

    def _price_redshift_uncached(
        self,
        node_type: str,
        number_of_nodes: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a Redshift cluster.

        Calculates Redshift cost based on node type and number of nodes.
        Pricing is per-node per-hour.

        Pricing (us-east-1 on-demand):
        - dc2.large: $0.25/hour per node
        - dc2.8xlarge: $4.80/hour per node
        - ra3.large: $0.543/hour per node
        - ra3.xlplus: $1.086/hour per node
        - ra3.4xlarge: $3.26/hour per node
        - ra3.16xlarge: $13.04/hour per node
        - rg.large: $0.3801/hour per node
        - rg.xlarge: $0.7602/hour per node
        - rg.4xlarge: $3.04267/hour per node
        - rg.12xlarge: $9.128/hour per node

        Args:
            node_type: Redshift node type (e.g., 'dc2.large', 'ra3.xlplus').
            number_of_nodes: Number of nodes in the cluster.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this Redshift cluster.
        """
        # Default hourly prices by node type
        DEFAULT_PRICES: dict[str, float] = {
            "dc2.large": 0.25,
            "dc2.8xlarge": 4.80,
            "ra3.large": 0.543,
            "ra3.xlplus": 1.086,
            "ra3.4xlarge": 3.26,
            "ra3.16xlarge": 13.04,
            "rg.large": 0.3801,
            "rg.xlarge": 0.7602,
            "rg.4xlarge": 3.04267,
            "rg.12xlarge": 9.128,
        }

        default_price = DEFAULT_PRICES.get(node_type, 0.25)  # Default to dc2.large

        try:
            per_node_price = float(
                self._lookup(
                    "redshift",
                    region,
                    "on_demand",
                    node_type,
                    "hourly_price",
                    default=default_price,
                )
            )

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error looking up Redshift price for %s in %s: %s. Using default.",
                node_type,
                region,
                e,
            )
            self._record_fallback(
                "redshift", region, f"on_demand.{node_type}.hourly_price", default_price
            )
            per_node_price = default_price

        logger.debug(
            "Redshift hourly cost for %s x%d: $%.4f",
            node_type,
            number_of_nodes,
            per_node_price * number_of_nodes,
        )
        return [
            LineItem(
                usage_type=regional(f"Node:{node_type}", region),
                operation="RunComputeNode:0001",
                unit="Hrs",
                quantity=Decimal(number_of_nodes),
                rate=Decimal(str(per_node_price)),
                product_attributes={
                    "region": region,
                    "node_type": node_type,
                    "number_of_nodes": str(number_of_nodes),
                },
            )
        ]

    def get_redshift_hourly_price(
        self,
        node_type: str,
        number_of_nodes: int,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for a Redshift cluster."""
        return _sum_line_items(
            self.price_redshift(
                node_type=node_type,
                number_of_nodes=number_of_nodes,
                region=region,
            )
        )

    #: SQL Server EE classes whose licence-excluded price is omitted from the
    #: artifact (C5). A fallback reuses the licence-included price of the same
    #: size in an equivalent family where one exists, then floors at EC2 (below).
    _SQLSERVER_EE_EQUIVALENT_FAMILY: dict[str, str] = {
        "m7i": "m6i",
        "m8a": "m6i",
        "m8i": "m6i",
        "r7i": "r6i",
        "r8a": "r6i",
        "r8i": "r6i",
        "x2m": "x2iedn",
    }

    def _sqlserver_ee_fallback(self, db_instance_class: str, region: str, default: float) -> float:
        """Fallback for a SQL Server EE class with no licence-included row.

        The artifact deliberately omits the 55 licence-excluded classes, so a
        lookup for one falls back here. That fallback must never bill below the
        underlying EC2 infrastructure cost (contract C5): use a same-size
        licence-included sibling family where the offer has one, then floor at
        the EC2 on-demand rate for the instance type. Unknown classes with no
        EC2 row keep the engine default.
        """
        price = float(default)
        parts = db_instance_class.split(".")
        if len(parts) != 3 or parts[0] != "db":
            return price

        _, family, size = parts
        sibling_family = self._SQLSERVER_EE_EQUIVALENT_FAMILY.get(family, family)
        found, _reason, sibling = self._traverse(
            "rds", region, "sqlserver-ee", f"db.{sibling_family}.{size}", "hourly_price"
        )
        if found and sibling is not None:
            price = max(price, float(sibling))

        found, _reason, ec2_price = self._traverse(
            "ec2", region, f"{family}.{size}", "hourly_price"
        )
        if found and ec2_price is not None:
            price = max(price, float(ec2_price))
        return price

    def price_rds(
        self,
        engine: str,
        db_instance_class: str,
        allocated_storage: int,
        storage_type: str,
        iops: int | None = None,
        multi_az: bool = False,
        region: str = "us-east-1",
        backup_storage_gb: float = 0.0,
        extended_support: bool = False,
        extended_support_tier: str = "yr1_yr2",
        engine_version: str = "8.0",
    ) -> list[LineItem]:
        """Get structured line items for an RDS instance.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(
            self._price_rds_cache(
                engine,
                db_instance_class,
                allocated_storage,
                storage_type,
                iops,
                multi_az,
                region,
                backup_storage_gb,
                extended_support,
                extended_support_tier,
                engine_version,
            )
        )

    def _price_rds_uncached(
        self,
        engine: str,
        db_instance_class: str,
        allocated_storage: int,
        storage_type: str,
        iops: int | None = None,
        multi_az: bool = False,
        region: str = "us-east-1",
        backup_storage_gb: float = 0.0,
        extended_support: bool = False,
        extended_support_tier: str = "yr1_yr2",
        engine_version: str = "8.0",
    ) -> list[LineItem]:
        """Get structured line items for an RDS instance.

        Calculates RDS cost decomposed into 4 components:
        - Compute instance: hourly on-demand rate (doubled for Multi-AZ)
        - Storage: monthly GB rate converted to hourly
        - Provisioned IOPS: for io1/io2 or gp3 custom IOPS above 3000 baseline
        - Backup storage: monthly GB rate converted to hourly

        Plus an optional RDS Extended Support surcharge (MySQL and PostgreSQL
        only), billed per vCPU-hour on the instance *and* its Multi-AZ standby.

        Pricing (us-east-1):
        - MySQL db.t3.micro: $0.017/hour
        - MySQL db.m5.large: $0.171/hour
        - PostgreSQL db.t3.micro: $0.018/hour
        - PostgreSQL db.m5.large: $0.178/hour
        - Storage gp2: $0.115/GB-month
        - Storage gp3: $0.115/GB-month
        - Storage io1/io2: $0.125/GB-month + $0.10/IOPS-month
        - gp3 IOPS above the 3000 baseline: $0.02/IOPS-month
        - Backup: $0.095/GB-month

        Args:
            engine: Database engine type (mysql, postgres, mariadb, oracle-ee, sqlserver-ee).
            db_instance_class: Instance class (e.g., 'db.m5.large').
            allocated_storage: Storage size in GB.
            storage_type: Storage type (gp2, gp3, io1, io2).
            iops: Provisioned IOPS (required for io1/io2, optional for gp3).
            multi_az: Whether Multi-AZ deployment is enabled.
            region: AWS region (default "us-east-1").
            backup_storage_gb: Backup storage size in GB (default 0.0).
            extended_support: Whether RDS Extended Support bills for this instance.
            extended_support_tier: Extended-support pricing year (yr1_yr2 or yr3).
            engine_version: Engine version, which names the extended-support usage type.

        Returns:
            List of LineItem objects for this RDS instance (>=4 line items).
        """
        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = Decimal("730")

        # Default instance prices by engine
        DEFAULT_PRICES: dict[str, dict[str, float]] = {
            "mysql": {
                "db.t3.micro": 0.017,
                "db.t3.small": 0.034,
                "db.t3.medium": 0.068,
                "db.m5.large": 0.171,
                "db.m5.xlarge": 0.342,
                "db.m5.2xlarge": 0.684,
                "db.r5.large": 0.24,
                "db.r5.xlarge": 0.48,
            },
            "postgres": {
                "db.t3.micro": 0.018,
                "db.t3.small": 0.036,
                "db.t3.medium": 0.072,
                "db.m5.large": 0.178,
                "db.m5.xlarge": 0.356,
                "db.r5.large": 0.25,
            },
            "mariadb": {
                "db.t3.micro": 0.017,
                "db.t3.small": 0.034,
                "db.t3.medium": 0.068,
                "db.m5.large": 0.171,
                "db.m5.xlarge": 0.342,
            },
            "oracle-ee": {
                "db.m5.large": 0.171,
                "db.m5.xlarge": 0.342,
                "db.r5.large": 0.233,
            },
            "sqlserver-ee": {
                # Licence-included classes from the 2026-11 offers. The 55
                # licence-excluded classes are omitted from the artifact and
                # floored at their EC2 infrastructure cost below (C5).
                "db.m5.large": 1.168,
                "db.m5.xlarge": 2.336,
                "db.m5.2xlarge": 4.672,
                "db.m5.4xlarge": 9.345,
                "db.r5.xlarge": 2.501,
                "db.r5.2xlarge": 5.002,
                "db.r5.4xlarge": 10.004,
            },
        }

        # Default storage prices (monthly)
        DEFAULT_STORAGE_PRICES: dict[str, float] = {
            "gp2_per_gb_month": 0.115,
            "gp3_per_gb_month": 0.115,
            "gp3_per_iops_month": 0.02,
            "io1_per_gb_month": 0.125,
            "io1_per_iops_month": 0.10,
            "io2_per_gb_month": 0.125,
            "io2_per_iops_month": 0.10,
            "backup_per_gb_month": 0.095,
        }

        try:
            # Get instance price
            engine_defaults = DEFAULT_PRICES.get(engine, DEFAULT_PRICES["mysql"])
            default_instance_price = engine_defaults.get(db_instance_class, 0.171)
            if engine == "sqlserver-ee":
                default_instance_price = self._sqlserver_ee_fallback(
                    db_instance_class, region, default_instance_price
                )
            instance_price = float(
                self._lookup(
                    "rds",
                    region,
                    engine,
                    db_instance_class,
                    "hourly_price",
                    default=default_instance_price,
                )
            )

            # Apply Multi-AZ multiplier (doubles the instance cost)
            if multi_az:
                instance_price *= 2.0

            # Calculate storage cost
            storage_key = f"{storage_type}_per_gb_month"
            storage_monthly_rate = self._lookup(
                "rds",
                region,
                "storage",
                storage_key,
                default=DEFAULT_STORAGE_PRICES.get(storage_key, 0.115),
            )

            # Calculate IOPS
            effective_iops = 0
            iops_monthly_rate = 0.0
            if storage_type in ("io1", "io2"):
                iops_key = f"{storage_type}_per_iops_month"
                iops_monthly_rate = float(
                    self._lookup(
                        "rds",
                        region,
                        "storage",
                        iops_key,
                        default=DEFAULT_STORAGE_PRICES.get(iops_key, 0.10),
                    )
                )
                if iops is not None:
                    effective_iops = iops
            elif storage_type == "gp3":
                iops_monthly_rate = float(
                    self._lookup(
                        "rds",
                        region,
                        "storage",
                        "gp3_per_iops_month",
                        default=DEFAULT_STORAGE_PRICES.get("gp3_per_iops_month", 0.005),
                    )
                )
                if iops is not None and iops > 3000:
                    effective_iops = iops - 3000

            # Backup storage rate
            backup_monthly_rate = float(
                self._lookup(
                    "rds",
                    region,
                    "storage",
                    "backup_per_gb_month",
                    default=DEFAULT_STORAGE_PRICES.get("backup_per_gb_month", 0.095),
                )
            )

            items: list[LineItem] = [
                LineItem(
                    usage_type=regional(rds_instance(db_instance_class, multi_az=multi_az), region),
                    operation=rds_operation(engine),
                    unit="Hrs",
                    quantity=Decimal("1"),
                    rate=Decimal(str(instance_price)),
                    product_attributes={
                        "region": region,
                        "engine": engine,
                        "instanceType": db_instance_class,
                        "multi_az": str(multi_az),
                        "service": "rds",
                    },
                ),
                LineItem(
                    usage_type=rds_storage(storage_type, region, multi_az=multi_az),
                    operation="CreateDBInstance",
                    unit="GB-Mo",
                    quantity=Decimal(str(allocated_storage)) / HOURS_PER_MONTH,
                    rate=Decimal(str(storage_monthly_rate)),
                    product_attributes={
                        "region": region,
                        "engine": engine,
                        "volumeType": storage_type,
                        "service": "rds",
                    },
                ),
                LineItem(
                    usage_type=regional("RDS:ChargedBackupUsage", region),
                    operation="Not Applicable",
                    unit="GB-Mo",
                    quantity=Decimal(str(backup_storage_gb)) / HOURS_PER_MONTH,
                    rate=Decimal(str(backup_monthly_rate)),
                    product_attributes={
                        "region": region,
                        "engine": engine,
                        "service": "rds",
                    },
                ),
            ]
            iops_usage_type = rds_iops(storage_type, region, multi_az=multi_az)
            if iops_usage_type is not None:
                items.insert(
                    2,
                    LineItem(
                        usage_type=iops_usage_type,
                        operation="CreateDBInstance",
                        unit="IOPS-Mo",
                        quantity=Decimal(str(effective_iops)) / HOURS_PER_MONTH,
                        rate=Decimal(str(iops_monthly_rate)),
                        product_attributes={
                            "region": region,
                            "engine": engine,
                            "volumeType": storage_type,
                            "service": "rds",
                        },
                    ),
                )
            extended_item = self._rds_extended_support_item(
                engine=engine,
                db_instance_class=db_instance_class,
                region=region,
                multi_az=multi_az,
                extended_support=extended_support,
                extended_support_tier=extended_support_tier,
                engine_version=engine_version,
            )
            if extended_item is not None:
                items.append(extended_item)
            return items

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating RDS price for %s %s in %s: %s. Using default.",
                engine,
                db_instance_class,
                region,
                e,
            )
            engine_defaults = DEFAULT_PRICES.get(engine, DEFAULT_PRICES["mysql"])
            default_instance_price = engine_defaults.get(db_instance_class, 0.171)
            if engine == "sqlserver-ee":
                default_instance_price = self._sqlserver_ee_fallback(
                    db_instance_class, region, default_instance_price
                )
            if multi_az:
                default_instance_price *= 2.0
            self._record_fallback(
                "rds",
                region,
                f"{engine}.{db_instance_class}.hourly_price",
                default_instance_price,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        engine_defaults = DEFAULT_PRICES.get(engine, DEFAULT_PRICES["mysql"])
        default_instance_price = engine_defaults.get(db_instance_class, 0.171)
        if engine == "sqlserver-ee":
            default_instance_price = self._sqlserver_ee_fallback(
                db_instance_class, region, default_instance_price
            )
        if multi_az:
            default_instance_price *= 2.0

        fallback_items = [
            LineItem(
                usage_type=regional(rds_instance(db_instance_class, multi_az=multi_az), region),
                operation=rds_operation(engine),
                unit="Hrs",
                quantity=Decimal("1"),
                rate=Decimal(str(default_instance_price)),
                product_attributes={
                    "region": region,
                    "engine": engine,
                    "instanceType": db_instance_class,
                    "multi_az": str(multi_az),
                    "service": "rds",
                },
            ),
            LineItem(
                usage_type=rds_storage(storage_type, region, multi_az=multi_az),
                operation="CreateDBInstance",
                unit="GB-Mo",
                quantity=Decimal(str(allocated_storage)) / HOURS_PER_MONTH,
                rate=Decimal("0.115"),
                product_attributes={
                    "region": region,
                    "engine": engine,
                    "volumeType": storage_type,
                    "service": "rds",
                },
            ),
            LineItem(
                usage_type=regional("RDS:ChargedBackupUsage", region),
                operation="Not Applicable",
                unit="GB-Mo",
                quantity=Decimal("0"),
                rate=Decimal("0.095"),
                product_attributes={
                    "region": region,
                    "engine": engine,
                    "service": "rds",
                },
            ),
        ]
        fallback_iops_usage_type = rds_iops(storage_type, region, multi_az=multi_az)
        if fallback_iops_usage_type is not None:
            fallback_items.insert(
                2,
                LineItem(
                    usage_type=fallback_iops_usage_type,
                    operation="CreateDBInstance",
                    unit="IOPS-Mo",
                    quantity=Decimal("0"),
                    rate=Decimal("0.10"),
                    product_attributes={
                        "region": region,
                        "engine": engine,
                        "volumeType": storage_type,
                        "service": "rds",
                    },
                ),
            )
        extended_item = self._rds_extended_support_item(
            engine=engine,
            db_instance_class=db_instance_class,
            region=region,
            multi_az=multi_az,
            extended_support=extended_support,
            extended_support_tier=extended_support_tier,
            engine_version=engine_version,
        )
        if extended_item is not None:
            fallback_items.append(extended_item)
        return fallback_items

    def _rds_extended_support_item(
        self,
        engine: str,
        db_instance_class: str,
        region: str,
        multi_az: bool,
        extended_support: bool,
        extended_support_tier: str,
        engine_version: str,
    ) -> LineItem | None:
        """Build the RDS Extended Support surcharge line item, if one bills.

        Extended Support is a per-vCPU-hour surcharge for a major engine version
        past its end-of-standard-support date. AWS charges it for the standby of
        a Multi-AZ deployment too, so the quantity doubles there.

        Args:
            engine: Database engine type.
            db_instance_class: Instance class, which determines the vCPU count.
            region: AWS region.
            multi_az: Whether the deployment is Multi-AZ (bills a standby).
            extended_support: Whether extended support is billing.
            extended_support_tier: ``yr3``, or anything else for Year 1 and Year 2.
            engine_version: Engine version, which names the usage type.

        Returns:
            The surcharge LineItem, or None when extended support does not apply.
        """
        if not extended_support or engine not in ("mysql", "postgres"):
            return None

        tier = "yr3" if extended_support_tier == "yr3" else "yr1_yr2"
        rate_key = f"{engine}_{tier}_per_vcpu_hour"
        rate = self._lookup(
            "rds",
            region,
            "extended_support",
            rate_key,
            default=DEFAULT_RDS_EXTENDED_SUPPORT_RATES[rate_key],
        )
        vcpus = self.get_rds_vcpu_count(db_instance_class)
        quantity = Decimal(vcpus * (2 if multi_az else 1))
        return LineItem(
            usage_type=rds_extended_support(engine, engine_version, tier, region),
            operation="CreateDBInstance",
            unit="vCPU-Hours",
            quantity=quantity,
            rate=Decimal(str(rate)),
            product_attributes={"region": region, "engine": engine},
        )

    def get_rds_vcpu_count(
        self,
        db_instance_class: str,
    ) -> int:
        """Get the vCPU count of an RDS instance class.

        Used to scale the per-vCPU-hour Extended Support surcharge. The count
        depends only on the instance class, so it lives in the artifact's
        top-level ``global`` block rather than under a region. Unknown classes
        fall back to DEFAULT_RDS_VCPUS and record the fallback, so a class
        missing from the artifact surfaces rather than silently pricing
        extended support at zero.

        Args:
            db_instance_class: Instance class (e.g., 'db.m5.large').

        Returns:
            The vCPU count, at least 1.
        """
        found, reason, value = self._traverse_root(
            "global",
            "rds",
            "instance_vcpus",
            db_instance_class,
        )
        if found and isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            return value
        if found:
            reason = f"invalid value: {value!r}"
        self._record_fallback(
            "global",
            "*",
            f"rds.instance_vcpus.{db_instance_class}",
            DEFAULT_RDS_VCPUS,
            reason=reason,
        )
        return DEFAULT_RDS_VCPUS

    def get_rds_hourly_price(
        self,
        engine: str,
        db_instance_class: str,
        allocated_storage: int,
        storage_type: str,
        iops: int | None = None,
        multi_az: bool = False,
        region: str = "us-east-1",
        backup_storage_gb: float = 0.0,
        extended_support: bool = False,
        extended_support_tier: str = "yr1_yr2",
        engine_version: str = "8.0",
    ) -> float:
        """Get the hourly price for an RDS instance."""
        return _sum_line_items(
            self.price_rds(
                engine=engine,
                db_instance_class=db_instance_class,
                allocated_storage=allocated_storage,
                storage_type=storage_type,
                iops=iops,
                multi_az=multi_az,
                region=region,
                backup_storage_gb=backup_storage_gb,
                extended_support=extended_support,
                extended_support_tier=extended_support_tier,
                engine_version=engine_version,
            )
        )

    def price_aurora_cluster(
        self,
        engine: str,
        storage_gb: int,
        monthly_io_requests: int = 0,
        backup_storage_gb: int = 0,
        io_optimized: bool = False,
        region: str = "us-east-1",
        serving: bool = True,
    ) -> list[LineItem]:
        """Get the line items an Aurora cluster bills itself: storage, I/O and backup.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            engine: ``aurora-mysql`` or ``aurora-postgresql``.
            storage_gb: Size of the cluster volume in GB.
            monthly_io_requests: I/O requests per month, billed on Standard only.
            backup_storage_gb: Backup storage in GB beyond the free allocation.
            io_optimized: Whether the cluster uses Aurora I/O-Optimized.
            region: AWS region.
            serving: Whether the cluster is running. A stopped one does no I/O.

        Returns:
            Storage, then I/O on a running Standard cluster, then backup.
        """
        return list(
            self._price_aurora_cluster_cache(
                engine,
                storage_gb,
                monthly_io_requests,
                backup_storage_gb,
                io_optimized,
                region,
                serving,
            )
        )

    def _price_aurora_cluster_uncached(
        self,
        engine: str,
        storage_gb: int,
        monthly_io_requests: int,
        backup_storage_gb: int,
        io_optimized: bool,
        region: str,
        serving: bool,
    ) -> list[LineItem]:
        """Price an Aurora cluster. A missing rate is a recorded fallback to zero."""
        io_rate = None
        if io_optimized:
            storage_rate = self._lookup(
                "rds", region, "aurora", "io_optimized_storage_per_gb_month", default=0.0
            )
        else:
            storage_rate = self._lookup(
                "rds", region, "aurora", "storage_per_gb_month", default=0.0
            )
            if serving:
                io_rate = self._lookup(
                    "rds", region, "aurora", "io_requests_per_million", default=0.0
                )
        return _cluster_line_items(
            AURORA_CLUSTER_METERS,
            region=region,
            engine=engine,
            # AWS's price list has the bare operation for Standard storage and I/O and the
            # engine's code for the rest. It also lists Standard storage and I/O under
            # Aurora PostgreSQL's :0021 at the same price, so AWS may use either.
            shared_operation="CreateDBInstance",
            engine_operation=rds_operation(engine),
            io_optimized=io_optimized,
            storage_gb=storage_gb,
            storage_rate=storage_rate,
            monthly_io_requests=monthly_io_requests,
            io_rate_per_million=io_rate,
            backup_storage_gb=backup_storage_gb,
            backup_rate=self._lookup("rds", region, "aurora", "backup_per_gb_month", default=0.0),
        )

    def price_aurora_instance(
        self,
        engine: str,
        db_instance_class: str,
        average_acu: float | None = None,
        io_optimized: bool = False,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get the line item of one Aurora DB instance: its instance hour or ACU-hours.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            engine: ``aurora-mysql`` or ``aurora-postgresql``.
            db_instance_class: The DB instance class. Ignored for Serverless v2.
            average_acu: Average capacity units of a Serverless v2 instance, else None.
            io_optimized: Whether the instance's cluster uses Aurora I/O-Optimized.
            region: AWS region.

        Returns:
            A single line item.
        """
        return list(
            self._price_aurora_instance_cache(
                engine, db_instance_class, average_acu, io_optimized, region
            )
        )

    def _price_aurora_instance_uncached(
        self,
        engine: str,
        db_instance_class: str,
        average_acu: float | None,
        io_optimized: bool,
        region: str,
    ) -> list[LineItem]:
        """Price one Aurora instance. A missing rate is a recorded fallback to zero.

        The rate of the other storage configuration is never used in its place: it would
        be a plausible but wrong price.
        """
        if average_acu is not None:
            usage_type = aurora_serverless(region, io_optimized=io_optimized)
            unit, quantity = "ACU-Hr", Decimal(str(average_acu))
            if io_optimized:
                rate = self._lookup(
                    "rds", region, "aurora", "serverless_v2_io_optimized_per_acu_hour", default=0.0
                )
            else:
                rate = self._lookup(
                    "rds", region, "aurora", "serverless_v2_per_acu_hour", default=0.0
                )
        else:
            usage_type = aurora_instance(db_instance_class, region, io_optimized=io_optimized)
            unit, quantity = "Hrs", Decimal("1")
            rate = self._aurora_instance_rate(engine, db_instance_class, io_optimized, region)
        return [
            LineItem(
                usage_type=usage_type,
                operation=rds_operation(engine),
                unit=unit,
                quantity=quantity,
                rate=Decimal(str(rate)),
                product_attributes={
                    "region": region,
                    "engine": engine,
                    "instanceType": db_instance_class,
                    "service": "rds",
                },
            )
        ]

    def _aurora_instance_rate(
        self, engine: str, db_instance_class: str, io_optimized: bool, region: str
    ) -> Any:
        """Return an Aurora instance's hourly rate.

        The artifact keeps an Aurora MySQL rate only where it differs from the Aurora
        PostgreSQL one, so its absence is normal and not a fallback.
        """
        key = "io_optimized_hourly_price" if io_optimized else "hourly_price"
        if engine == "aurora-mysql":
            mysql_key = f"mysql_{key}"
            found, _, _ = self._traverse(
                "rds", region, "aurora", "instances", db_instance_class, mysql_key
            )
            if found:
                key = mysql_key
        return self._lookup(
            "rds", region, "aurora", "instances", db_instance_class, key, default=0.0
        )

    def price_sqs(
        self,
        fifo_queue: bool,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an SQS queue.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_sqs_cache(fifo_queue, monthly_requests, region))

    def _price_sqs_uncached(
        self,
        fifo_queue: bool,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an SQS queue.

        Calculates SQS cost based on:
        - Queue type: Standard ($0.40/million) or FIFO ($0.50/million)
        - Monthly requests (first million free per account)

        Pricing (us-east-1):
        - Standard queue: $0.40 per million requests after first million free
        - FIFO queue: $0.50 per million requests after first million free

        Note: For simulation purposes, we assume the free tier is not applicable
        to get consistent cost attribution per queue.

        Args:
            fifo_queue: Whether this is a FIFO queue.
            monthly_requests: Estimated monthly API requests.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this SQS queue.
        """
        # Default pricing per million requests
        DEFAULT_STANDARD_PRICE = 0.40
        DEFAULT_FIFO_PRICE = 0.50

        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = 730.0

        try:
            queue_type = "fifo" if fifo_queue else "standard"

            price_per_million = self._lookup(
                "sqs",
                region,
                queue_type,
                "requests_per_million",
                default=DEFAULT_FIFO_PRICE if fifo_queue else DEFAULT_STANDARD_PRICE,
            )

            # Calculate monthly cost based on requests
            # For simulation, we don't apply free tier to get per-queue costs
            millions_of_requests = monthly_requests / 1_000_000.0
            monthly_cost = millions_of_requests * float(price_per_million)

            # Convert to hourly
            hourly_cost = monthly_cost / HOURS_PER_MONTH

            logger.debug(
                "SQS hourly cost for %s queue with %d monthly requests: $%.6f",
                queue_type,
                monthly_requests,
                hourly_cost,
            )

            return [
                LineItem(
                    usage_type=sqs_requests(fifo_queue, region),
                    operation="SendMessage",
                    unit="Requests",
                    quantity=Decimal(monthly_requests) / Decimal("730"),
                    rate=Decimal(str(price_per_million)) / Decimal("1000000"),
                    product_attributes={
                        "region": region,
                        "fifo_queue": str(fifo_queue),
                    },
                )
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating SQS price for %s queue in %s: %s. Using default.",
                "FIFO" if fifo_queue else "Standard",
                region,
                e,
            )
            queue_type = "fifo" if fifo_queue else "standard"
            self._record_fallback(
                "sqs",
                region,
                f"{queue_type}.requests_per_million",
                DEFAULT_FIFO_PRICE if fifo_queue else DEFAULT_STANDARD_PRICE,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        price_per_million = DEFAULT_FIFO_PRICE if fifo_queue else DEFAULT_STANDARD_PRICE
        return [
            LineItem(
                usage_type=sqs_requests(fifo_queue, region),
                operation="SendMessage",
                unit="Requests",
                quantity=Decimal(monthly_requests) / Decimal("730"),
                rate=Decimal(str(price_per_million)) / Decimal("1000000"),
                product_attributes={
                    "region": region,
                    "fifo_queue": str(fifo_queue),
                },
            )
        ]

    def get_sqs_hourly_price(
        self,
        fifo_queue: bool,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an SQS queue."""
        return _sum_line_items(
            self.price_sqs(
                fifo_queue=fifo_queue,
                monthly_requests=monthly_requests,
                region=region,
            )
        )

    def price_s3(
        self,
        storage_class: str,
        storage_gb: float,
        region: str = "us-east-1",
        put_requests: int = 0,
        get_requests: int = 0,
        data_transfer_gb: float = 0.0,
        retrieval_gb: float = 0.0,
        retrieval_speed: str = "standard",
        access_tiers: AccessTiers = (),
        monitored_objects: int = 0,
    ) -> list[LineItem]:
        """Get structured line items for S3 storage and operations.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(
            self._price_s3_cache(
                storage_class,
                storage_gb,
                region,
                put_requests,
                get_requests,
                data_transfer_gb,
                retrieval_gb,
                retrieval_speed,
                access_tiers,
                monitored_objects,
            )
        )

    def _price_s3_uncached(
        self,
        storage_class: str,
        storage_gb: float,
        region: str = "us-east-1",
        put_requests: int = 0,
        get_requests: int = 0,
        data_transfer_gb: float = 0.0,
        retrieval_gb: float = 0.0,
        retrieval_speed: str = "standard",
        access_tiers: AccessTiers = (),
        monitored_objects: int = 0,
    ) -> list[LineItem]:
        """Get structured line items for S3 storage and operations.

        Calculates S3 cost based on:
        - Storage: GB-Mo rate, quantity = storage_gb / 730
        - PUT requests: per-1,000 rate (Tier 1 requests)
        - GET requests: per-1,000 rate (Tier 2 requests)
        - Data transfer: per-GB rate, quantity = data_transfer_gb / 730
        - Retrieval, Intelligent-Tiering access tiers and object monitoring: see
          :meth:`_s3_class_items`

        Pricing (us-east-1):
        - STANDARD: $0.023/GB-month
        - STANDARD_IA: $0.0125/GB-month
        - ONEZONE_IA: $0.01/GB-month
        - GLACIER: $0.0036/GB-month
        - GLACIER_IR: $0.004/GB-month
        - DEEP_ARCHIVE: no published storage row in the offer; a fallback is used
        - INTELLIGENT_TIERING: $0.023/GB-month
        - PUT requests: $0.005 per 1,000
        - GET requests: $0.0004 per 1,000
        - Data transfer out: $0.09 per GB

        Args:
            storage_class: S3 storage class (STANDARD, STANDARD_IA, etc.).
            storage_gb: Amount of storage in GB.
            region: AWS region (default "us-east-1").
            put_requests: Estimated PUT/POST/LIST requests (Tier 1) for the period.
            get_requests: Estimated GET/SELECT requests (Tier 2) for the period.
            data_transfer_gb: Estimated data transfer out in GB.
            retrieval_gb: GB read per month from a class that bills retrieval.
            retrieval_speed: ``standard`` or ``bulk``, for GLACIER.
            access_tiers: Share of the data in each Intelligent-Tiering access tier; empty
                when it is all in Frequent Access.
            monitored_objects: Objects Intelligent-Tiering monitors.

        Returns:
            List of LineItem objects for this S3 resource with non-unit quantities.
        """
        # Default prices per GB per month
        DEFAULT_PRICES: dict[str, float] = {
            "STANDARD": 0.023,
            "STANDARD_IA": 0.0125,
            "ONEZONE_IA": 0.01,
            "GLACIER": 0.0036,
            "GLACIER_IR": 0.004,
            "DEEP_ARCHIVE": 0.00099,
            "INTELLIGENT_TIERING": 0.023,
        }

        DEFAULT_REQUEST_PRICES: dict[str, float] = {
            "put_per_1000": 0.005,
            "get_per_1000": 0.0004,
        }
        DEFAULT_DATA_TRANSFER_OUT_PER_GB = 0.09
        HOURS_PER_MONTH = Decimal("730")

        class_items = self._s3_class_items(
            storage_class,
            storage_gb,
            region,
            retrieval_gb=retrieval_gb,
            retrieval_speed=retrieval_speed,
            access_tiers=access_tiers,
            monitored_objects=monitored_objects,
        )
        # The storage item below is the Frequent Access tier of a divided bucket.
        frequent = Decimal(str(dict(access_tiers).get("frequent", 0))) if access_tiers else 1

        try:
            price_per_gb_month = self._lookup(
                "s3",
                region,
                "storage",
                storage_class,
                "per_gb_month",
                default=DEFAULT_PRICES.get(storage_class, 0.023),
            )

            items: list[LineItem] = []

            # 1. Storage line item
            storage_qty = (
                Decimal(str(storage_gb)) * frequent / HOURS_PER_MONTH
                if storage_gb > 0
                else Decimal("0")
            )
            storage_rate = Decimal(str(price_per_gb_month))
            items.append(
                LineItem(
                    usage_type=s3_storage(storage_class, region),
                    operation="StandardStorage",
                    unit="GB-Mo",
                    quantity=storage_qty,
                    rate=storage_rate,
                    product_attributes={
                        "region": region,
                        "storage_class": storage_class,
                        "storageClass": s3_storage_class_attribute(storage_class),
                        "service": "s3",
                    },
                    tiers=self._volume_tiers(
                        "s3", region, "storage", storage_class, "per_gb_month_above"
                    ),
                )
            )
            if not frequent:
                items.clear()

            # 2. PUT requests line item (if non-zero)
            if put_requests > 0:
                put_price = self._lookup(
                    "s3",
                    region,
                    "requests",
                    "put_per_1000",
                    default=DEFAULT_REQUEST_PRICES["put_per_1000"],
                )
                put_rate = Decimal(str(put_price)) / Decimal("1000")
                items.append(
                    LineItem(
                        usage_type=regional("Requests-Tier1", region),
                        operation="PutObject",
                        unit="Requests",
                        quantity=Decimal(str(put_requests)),
                        rate=put_rate,
                        product_attributes={
                            "region": region,
                            "service": "s3",
                        },
                    )
                )

            # 3. GET requests line item (if non-zero)
            if get_requests > 0:
                get_price = self._lookup(
                    "s3",
                    region,
                    "requests",
                    "get_per_1000",
                    default=DEFAULT_REQUEST_PRICES["get_per_1000"],
                )
                get_rate = Decimal(str(get_price)) / Decimal("1000")
                items.append(
                    LineItem(
                        usage_type=regional("Requests-Tier2", region),
                        operation="GetObject",
                        unit="Requests",
                        quantity=Decimal(str(get_requests)),
                        rate=get_rate,
                        product_attributes={
                            "region": region,
                            "service": "s3",
                        },
                    )
                )

            # 4. Data transfer line item (if non-zero)
            if data_transfer_gb > 0:
                dt_price = self._lookup(
                    "s3",
                    region,
                    "data_transfer",
                    "out_per_gb",
                    default=DEFAULT_DATA_TRANSFER_OUT_PER_GB,
                )
                dt_rate = Decimal(str(dt_price))
                items.append(
                    LineItem(
                        usage_type=regional("DataTransfer-Out-Bytes", region),
                        operation="GetObject",
                        unit="GB",
                        quantity=Decimal(str(data_transfer_gb)) / HOURS_PER_MONTH,
                        rate=dt_rate,
                        product_attributes={
                            "region": region,
                            "service": "s3",
                        },
                        tiers=self._volume_tiers("s3", region, "data_transfer", "out_per_gb_above"),
                    )
                )

            return [*items, *class_items]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating S3 price for %s in %s: %s. Using default.",
                storage_class,
                region,
                e,
            )
            self._record_fallback(
                "s3",
                region,
                f"storage.{storage_class}.per_gb_month",
                DEFAULT_PRICES.get(storage_class, 0.023),
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        price_per_gb_month = DEFAULT_PRICES.get(storage_class, 0.023)
        storage_rate = Decimal(str(price_per_gb_month))
        storage_qty = (
            Decimal(str(storage_gb)) * frequent / HOURS_PER_MONTH
            if storage_gb > 0
            else Decimal("0")
        )
        items = [
            LineItem(
                usage_type=s3_storage(storage_class, region),
                operation="StandardStorage",
                unit="GB-Mo",
                quantity=storage_qty,
                rate=storage_rate,
                product_attributes={
                    "region": region,
                    "storage_class": storage_class,
                    "storageClass": s3_storage_class_attribute(storage_class),
                    "service": "s3",
                },
            )
        ]
        if put_requests > 0:
            items.append(
                LineItem(
                    usage_type=regional("Requests-Tier1", region),
                    operation="PutObject",
                    unit="Requests",
                    quantity=Decimal(str(put_requests)),
                    rate=Decimal("0.005") / Decimal("1000"),
                    product_attributes={
                        "region": region,
                        "service": "s3",
                    },
                )
            )
        if get_requests > 0:
            items.append(
                LineItem(
                    usage_type=regional("Requests-Tier2", region),
                    operation="GetObject",
                    unit="Requests",
                    quantity=Decimal(str(get_requests)),
                    rate=Decimal("0.0004") / Decimal("1000"),
                    product_attributes={
                        "region": region,
                        "service": "s3",
                    },
                )
            )
        if data_transfer_gb > 0:
            items.append(
                LineItem(
                    usage_type=regional("DataTransfer-Out-Bytes", region),
                    operation="GetObject",
                    unit="GB",
                    quantity=Decimal(str(data_transfer_gb)) / HOURS_PER_MONTH,
                    rate=Decimal(str(DEFAULT_DATA_TRANSFER_OUT_PER_GB)),
                    product_attributes={
                        "region": region,
                        "service": "s3",
                    },
                )
            )
        return [*items, *class_items]

    def _s3_class_items(
        self,
        storage_class: str,
        storage_gb: float,
        region: str,
        *,
        retrieval_gb: float,
        retrieval_speed: str,
        access_tiers: AccessTiers,
        monitored_objects: int,
    ) -> list[LineItem]:
        """Price what only some S3 storage classes bill, per hour.

        The defaults are the us-east-1 rates, recorded as fallbacks when they are used.

        Args:
            storage_class: S3 storage class.
            storage_gb: GB stored in the whole bucket.
            region: AWS region.
            retrieval_gb: GB read per month.
            retrieval_speed: ``standard`` or ``bulk``, for GLACIER.
            access_tiers: Share of the data in each Intelligent-Tiering access tier.
            monitored_objects: Objects Intelligent-Tiering monitors.

        Returns:
            One item for each access tier below Frequent Access, then monitoring and
            retrieval, without the ones the bucket does not use.
        """
        hours_per_month = Decimal(730)
        attributes = {"region": region, "storage_class": storage_class, "service": "s3"}
        items: list[LineItem] = []
        for tier, share in access_tiers:
            if tier == "frequent":
                continue
            base, operation = usage_types.S3_ACCESS_TIER_USAGE[tier]
            price_key, default = _S3_ACCESS_TIER_PRICES[tier]
            rate = self._lookup("s3", region, "intelligent_tiering", price_key, default=default)
            items.append(
                LineItem(
                    usage_type=regional(base, region),
                    operation=operation,
                    unit="GB-Mo",
                    quantity=Decimal(str(storage_gb)) * Decimal(str(share)) / hours_per_month,
                    rate=_decimal_rate(rate),
                    product_attributes={
                        **attributes,
                        "storageClass": s3_storage_class_attribute(storage_class),
                        "access_tier": tier,
                    },
                )
            )
        if monitored_objects > 0:
            per_1000 = self._lookup(
                "s3", region, "intelligent_tiering", "monitoring_per_1000_objects", default=0.0025
            )
            items.append(
                LineItem(
                    usage_type=regional("Monitoring-Automation-INT", region),
                    operation="",
                    unit="Objects",
                    quantity=Decimal(monitored_objects) / hours_per_month,
                    rate=_decimal_rate(per_1000) / 1000,
                    product_attributes=attributes,
                    meter="Object Monitoring",
                )
            )
        if retrieval_gb > 0:
            if storage_class != "GLACIER":
                base, operation = usage_types.S3_RETRIEVAL_USAGE[storage_class], "GetObject"
                rate = self._lookup(
                    "s3",
                    region,
                    "retrieval",
                    storage_class,
                    "per_gb",
                    default=_S3_RETRIEVAL_DEFAULTS[storage_class],
                )
            elif retrieval_speed == "bulk":
                # Free in every region, so the pricing file has no key for it.
                base, operation, rate = "Bulk-Retrieval-Bytes", "RestoreObject", 0
            else:
                base, operation = "Standard-Retrieval-Bytes", "RestoreObject"
                rate = self._lookup(
                    "s3", region, "retrieval", "GLACIER", "standard_per_gb", default=0.01
                )
            items.append(
                LineItem(
                    usage_type=regional(base, region),
                    operation=operation,
                    unit="GB",
                    quantity=Decimal(str(retrieval_gb)) / hours_per_month,
                    rate=_decimal_rate(rate),
                    product_attributes=(
                        {**attributes, "retrieval_speed": retrieval_speed}
                        if storage_class == "GLACIER"
                        else attributes
                    ),
                    meter="Data Retrieval",
                )
            )
        return items

    def price_s3_charges(
        self, charges: Iterable[S3Charge], region: str = "us-east-1"
    ) -> list[LineItem]:
        """Price what an S3 bucket is billed for once.

        The defaults are the us-east-1 rates, recorded as fallbacks when they are used.

        Args:
            charges: Early deletions and lifecycle transitions.
            region: AWS region.

        Returns:
            One item per charge, for the whole charge rather than for an hour of it.
        """
        items: list[LineItem] = []
        for kind, storage_class, quantity in charges:
            attributes = {"region": region, "storage_class": storage_class, "service": "s3"}
            if kind == "early_delete":
                rate = self._lookup(
                    "s3",
                    region,
                    "early_delete",
                    storage_class,
                    default=_S3_EARLY_DELETE_DEFAULTS[storage_class],
                )
                items.append(
                    LineItem(
                        usage_type=regional(
                            usage_types.S3_EARLY_DELETE_USAGE[storage_class], region
                        ),
                        operation="",
                        unit="GB-Mo",
                        quantity=quantity,
                        rate=_decimal_rate(rate),
                        product_attributes=attributes,
                        meter="Early Deletion",
                    )
                )
                continue
            base, operation = usage_types.S3_TRANSITION_USAGE[storage_class]
            per_1000 = self._lookup(
                "s3",
                region,
                "lifecycle_transition",
                storage_class,
                default=_S3_TRANSITION_DEFAULTS[storage_class],
            )
            items.append(
                LineItem(
                    usage_type=regional(base, region),
                    operation=operation,
                    unit="Requests",
                    quantity=quantity,
                    rate=_decimal_rate(per_1000) / 1000,
                    product_attributes=attributes,
                    meter="Lifecycle Transitions",
                )
            )
        return items

    def get_s3_hourly_price(
        self,
        storage_class: str,
        storage_gb: float,
        region: str = "us-east-1",
        put_requests: int = 0,
        get_requests: int = 0,
        data_transfer_gb: float = 0.0,
    ) -> float:
        """Get the hourly price for S3 storage."""
        return _sum_line_items(
            self.price_s3(
                storage_class=storage_class,
                storage_gb=storage_gb,
                region=region,
                put_requests=put_requests,
                get_requests=get_requests,
                data_transfer_gb=data_transfer_gb,
            )
        )

    def price_sns(
        self,
        monthly_notifications: int,
        region: str = "us-east-1",
        fifo_topic: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an SNS topic.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_sns_cache(monthly_notifications, region, fifo_topic))

    def _price_sns_uncached(
        self,
        monthly_notifications: int,
        region: str = "us-east-1",
        fifo_topic: bool = False,
    ) -> list[LineItem]:
        """Get structured line items for an SNS topic.

        Calculates SNS cost based on:
        - Topic type: Standard ($0.50/million) or FIFO ($0.30/million)
        - Monthly notifications (publish requests)

        Pricing (us-east-1):
        - Standard topic: $0.50 per million publishes
        - FIFO topic: $0.30 per million publishes
        - Delivery costs vary by protocol (HTTP, SQS, Lambda, etc.)

        Note: For simulation purposes, we only calculate publish costs.
        Delivery costs depend on subscriber protocols and are not included.

        Args:
            monthly_notifications: Estimated monthly publish requests.
            region: AWS region (default "us-east-1").
            fifo_topic: Whether this is a FIFO topic.

        Returns:
            List of LineItem objects for this SNS topic.
        """
        # Default pricing per million publishes, by topic type.
        DEFAULT_PUBLISH_PRICES: dict[str, float] = {
            "standard_per_million": 0.50,
            "fifo_per_million": 0.30,
        }

        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = 730.0

        try:
            price_key = "fifo_per_million" if fifo_topic else "standard_per_million"
            price_per_million = self._lookup(
                "sns", region, "publish", price_key, default=DEFAULT_PUBLISH_PRICES[price_key]
            )

            # Calculate monthly cost based on notifications
            millions_of_notifications = monthly_notifications / 1_000_000.0
            monthly_cost = millions_of_notifications * float(price_per_million)

            # Convert to hourly
            hourly_cost = monthly_cost / HOURS_PER_MONTH

            logger.debug(
                "SNS hourly cost for %s topic with %d monthly notifications: $%.6f",
                "FIFO" if fifo_topic else "Standard",
                monthly_notifications,
                hourly_cost,
            )

            return [
                LineItem(
                    usage_type=regional(
                        "F-Request-Tier1" if fifo_topic else "Requests-Tier1", region
                    ),
                    operation="Publish",
                    unit="Requests",
                    quantity=Decimal(monthly_notifications) / Decimal("730"),
                    rate=Decimal(str(price_per_million)) / Decimal("1000000"),
                    product_attributes={
                        "region": region,
                        "fifo_topic": str(fifo_topic),
                    },
                )
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating SNS price for %s topic in %s: %s. Using default.",
                "FIFO" if fifo_topic else "Standard",
                region,
                e,
            )
            price_key = "fifo_per_million" if fifo_topic else "standard_per_million"
            self._record_fallback(
                "sns",
                region,
                f"publish.{price_key}",
                DEFAULT_PUBLISH_PRICES[price_key],
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        return [
            LineItem(
                usage_type=regional("F-Request-Tier1" if fifo_topic else "Requests-Tier1", region),
                operation="Publish",
                unit="Requests",
                quantity=Decimal(monthly_notifications) / Decimal("730"),
                rate=Decimal(str(DEFAULT_PUBLISH_PRICES[price_key])) / Decimal("1000000"),
                product_attributes={
                    "region": region,
                    "fifo_topic": str(fifo_topic),
                },
            )
        ]

    def get_sns_hourly_price(
        self,
        monthly_notifications: int,
        region: str = "us-east-1",
        fifo_topic: bool = False,
    ) -> float:
        """Get the hourly price for an SNS topic."""
        return _sum_line_items(
            self.price_sns(
                monthly_notifications=monthly_notifications,
                region=region,
                fifo_topic=fifo_topic,
            )
        )

    def get_regional_data_transfer_rate(self, region: str = "us-east-1") -> float:
        """Return AWS's per-GB regional data-transfer rate for ``region``.

        The rate is a top-level artifact key (``data_transfer.regional_per_gb``)
        rather than a per-service, per-region one: AWS charges the same $0.01/GB
        in every standard region, with no volume tiers, for traffic between
        Availability Zones of one region. A missing or invalid value records a
        pricing fallback and returns the published default, so a degraded
        snapshot still bills at a real rate rather than zero.

        Args:
            region: AWS region code, used only to key the recorded fallback.

        Returns:
            The rate in USD per GB.
        """
        found, reason, node = self._traverse_root("data_transfer", "regional_per_gb")
        if not found or node is None:
            self._record_fallback(
                "data_transfer",
                region,
                "data_transfer.regional_per_gb",
                DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB,
                reason=reason,
            )
            return DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB
        try:
            rate = float(node)
        except (TypeError, ValueError) as e:
            self._record_fallback(
                "data_transfer",
                region,
                "data_transfer.regional_per_gb",
                DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB,
                reason=f"invalid value: {e}",
            )
            return DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB
        if rate <= 0:
            self._record_fallback(
                "data_transfer",
                region,
                "data_transfer.regional_per_gb",
                DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB,
                reason=f"invalid value: {rate!r}",
            )
            return DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB
        return rate

    def price_regional_data_transfer(
        self,
        gb_per_hour: float,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Price one side of an inter-AZ data transfer for one hour.

        AWS bills ``DataTransfer-Regional-Bytes`` in both directions at the
        same per-GB rate, so a flow is rendered as two of these line items,
        one pinned to each Availability Zone. There is no hourly fee and no
        tier, so this always returns exactly one line item.

        Args:
            gb_per_hour: One-way GB this side of the connection billed this hour.
            region: AWS region code the transfer happens in.

        Returns:
            A single :class:`LineItem` denominated in GB.
        """
        rate = self.get_regional_data_transfer_rate(region)
        return [
            LineItem(
                usage_type=regional("DataTransfer-Regional-Bytes", region),
                operation="DataTransfer-Regional",
                unit="GB",
                quantity=Decimal(str(gb_per_hour)),
                rate=Decimal(str(rate)),
                product_attributes={"region": region, "service": "data_transfer"},
            )
        ]

    def get_inter_region_data_transfer_rate(self, from_region: str, to_region: str) -> float:
        """Get AWS's rate for data sent from one region to another, per GB.

        The artifact stores one ``default`` per source region plus the
        destinations that differ (``data_transfer.inter_region_per_gb``). A
        destination AWS publishes no rate for (``unpriced``), one the artifact
        does not know, or an unusable value records a pricing fallback and
        returns the source region's default rate, else the published us-east-1
        rate.

        Args:
            from_region: AWS region code the data leaves. It is the side billed.
            to_region: AWS region code the data arrives in.

        Returns:
            The rate in USD per GB.
        """
        found, reason, default = self._traverse_root(
            "data_transfer", "inter_region_per_gb", from_region, "default"
        )
        rate = default
        if found:
            _, _, unpriced = self._traverse_root(
                "data_transfer", "inter_region_per_gb", from_region, "unpriced"
            )
            differs, _, exception = self._traverse_root(
                "data_transfer", "inter_region_per_gb", from_region, "exceptions", to_region
            )
            if differs:
                rate = exception
            # Every region the snapshot covers is itself a source region.
            found, reason, _ = self._traverse_root(
                "data_transfer", "inter_region_per_gb", to_region, "default"
            )
            if unpriced and to_region in unpriced:
                found, reason = False, f"AWS publishes no rate from {from_region} to {to_region}"

        def usable(value: Any) -> float | None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number > 0 else None

        priced = usable(rate)
        if found and priced is not None:
            return priced
        if found:
            reason = f"invalid value: {rate!r}"
        fallback = usable(default) or DEFAULT_INTER_REGION_DATA_TRANSFER_PER_GB
        self._record_fallback(
            "data_transfer",
            from_region,
            f"data_transfer.inter_region_per_gb.{to_region}",
            fallback,
            reason=reason,
        )
        return fallback

    def price_inter_region_data_transfer(
        self,
        gb_per_hour: float,
        region: str,
        other_region: str,
        *,
        outbound: bool,
    ) -> list[LineItem]:
        """Price one side of a data transfer between two regions for one hour.

        AWS writes a line item on both sides, each named from its own region
        (``USE1-USE2-AWS-Out-Bytes`` where the data leaves and
        ``USE2-USE1-AWS-In-Bytes`` where it arrives), and charges only the
        sending side: every inbound row in the AWSDataTransfer offer is $0. The
        offer's ``operation`` is blank for both.

        Args:
            gb_per_hour: GB transferred this hour.
            region: AWS region code this side bills in.
            other_region: AWS region code at the other end.
            outbound: Whether ``region`` sends the data.

        Returns:
            A single :class:`LineItem` denominated in GB.
        """
        rate = self.get_inter_region_data_transfer_rate(region, other_region) if outbound else 0.0
        return [
            LineItem(
                usage_type=inter_region_transfer(region, other_region, outbound=outbound),
                operation="",
                unit="GB",
                quantity=Decimal(str(gb_per_hour)),
                rate=Decimal(str(rate)),
                product_attributes={
                    "region": region,
                    "service": "data_transfer",
                    "transfer_type": inter_region_transfer_type(outbound=outbound),
                    "from_region_code": region,
                    "to_region_code": other_region,
                },
                meter="Data Transfer",
            )
        ]

    def price_data_transfer(
        self,
        gb_per_hour: float,
        region: str,
        from_region: str,
        to_region: str,
    ) -> list[LineItem]:
        """Price one side of a declared traffic flow, within or between regions.

        Args:
            gb_per_hour: GB this side bills this hour.
            region: AWS region code this side bills in, one of the next two.
            from_region: AWS region code the data leaves.
            to_region: AWS region code the data arrives in.

        Returns:
            A single :class:`LineItem` denominated in GB.
        """
        if from_region == to_region:
            return self.price_regional_data_transfer(gb_per_hour, region)
        outbound = region == from_region
        return self.price_inter_region_data_transfer(
            gb_per_hour, region, to_region if outbound else from_region, outbound=outbound
        )

    def price_natgateway(
        self,
        data_processed_gb: float = 0.0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a NAT Gateway.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_natgateway_cache(data_processed_gb, region))

    def _price_natgateway_uncached(
        self,
        data_processed_gb: float = 0.0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a NAT Gateway.

        Calculates NAT Gateway cost based on:
        - Hourly charge: Fixed per-hour rate ($0.045/hour in us-east-1)
        - Data processing charge: Per GB processed ($0.045/GB in us-east-1)

        Pricing (us-east-1):
        - Hourly: $0.045/hour
        - Data processing: $0.045/GB

        Args:
            data_processed_gb: Amount of data processed in GB during this hour.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this NAT Gateway.
        """
        # Default pricing
        DEFAULT_HOURLY_PRICE = 0.045
        DEFAULT_DATA_PROCESSING_PRICE = 0.045

        try:
            hourly_price = float(
                self._lookup("natgateway", region, "hourly_price", default=DEFAULT_HOURLY_PRICE)
            )
            data_processing_price = float(
                self._lookup(
                    "natgateway",
                    region,
                    "data_processing_per_gb",
                    default=DEFAULT_DATA_PROCESSING_PRICE,
                )
            )

            logger.debug(
                "NAT Gateway hourly cost in %s: base=$%.4f, data=%.2fGB (rate=$%.4f/GB)",
                region,
                hourly_price,
                data_processed_gb,
                data_processing_price,
            )

            return [
                LineItem(
                    usage_type=regional("NatGateway-Hours", region),
                    operation="NatGateway",
                    unit="Hrs",
                    quantity=Decimal("1"),
                    rate=Decimal(str(hourly_price)),
                    product_attributes={"region": region, "service": "natgateway"},
                ),
                LineItem(
                    usage_type=regional("NatGateway-Bytes", region),
                    operation="NatGateway",
                    unit="GB",
                    quantity=Decimal(str(data_processed_gb)),
                    rate=Decimal(str(data_processing_price)),
                    product_attributes={"region": region, "service": "natgateway"},
                ),
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating NAT Gateway price in %s: %s. Using default.",
                region,
                e,
            )
            self._record_fallback(
                "natgateway",
                region,
                "hourly_price",
                DEFAULT_HOURLY_PRICE,
                reason=f"invalid value: {e}",
            )
        return [
            LineItem(
                usage_type=regional("NatGateway-Hours", region),
                operation="NatGateway",
                unit="Hrs",
                quantity=Decimal("1"),
                rate=Decimal(str(DEFAULT_HOURLY_PRICE)),
                product_attributes={"region": region, "service": "natgateway"},
            ),
            LineItem(
                usage_type=regional("NatGateway-Bytes", region),
                operation="NatGateway",
                unit="GB",
                quantity=Decimal(str(data_processed_gb)),
                rate=Decimal(str(DEFAULT_DATA_PROCESSING_PRICE)),
                product_attributes={"region": region, "service": "natgateway"},
            ),
        ]

    def get_natgateway_hourly_price(
        self,
        data_processed_gb: float = 0.0,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for a NAT Gateway."""
        return _sum_line_items(
            self.price_natgateway(
                data_processed_gb=data_processed_gb,
                region=region,
            )
        )

    def price_cloudwatchlogs(
        self,
        stored_gb: float,
        ingested_gb_per_month: float,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for CloudWatch Logs.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_cloudwatchlogs_cache(stored_gb, ingested_gb_per_month, region))

    def _price_cloudwatchlogs_uncached(
        self,
        stored_gb: float,
        ingested_gb_per_month: float,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for CloudWatch Logs.

        Calculates CloudWatch Logs cost based on:
        - Ingestion: Per GB of log data ingested
        - Storage: Per GB-month of log data stored

        Pricing (us-east-1):
        - Ingestion: $0.50/GB
        - Storage: $0.03/GB-month

        Note: Analysis/query costs (Logs Insights) are not included as they
        depend on actual query usage.

        Args:
            stored_gb: Amount of log data stored in GB.
            ingested_gb_per_month: Estimated monthly log ingestion in GB.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for CloudWatch Logs.
        """
        # Default pricing
        DEFAULT_INGESTION_PER_GB = 0.50
        DEFAULT_STORAGE_PER_GB_MONTH = 0.03

        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = 730.0

        try:
            ingestion_per_gb = self._lookup(
                "cloudwatchlogs", region, "ingestion_per_gb", default=DEFAULT_INGESTION_PER_GB
            )
            storage_per_gb_month = self._lookup(
                "cloudwatchlogs",
                region,
                "storage_per_gb_month",
                default=DEFAULT_STORAGE_PER_GB_MONTH,
            )

            # Calculate storage cost (hourly from monthly)
            storage_cost = (float(storage_per_gb_month) * stored_gb) / HOURS_PER_MONTH

            # Calculate ingestion cost (hourly from monthly estimate)
            ingestion_cost = (float(ingestion_per_gb) * ingested_gb_per_month) / HOURS_PER_MONTH

            total_cost = storage_cost + ingestion_cost

            logger.debug(
                "CloudWatch Logs hourly cost in %s: stored=%.2fGB ($%.6f), "
                "ingested=%.2fGB/month ($%.6f), total=$%.6f",
                region,
                stored_gb,
                storage_cost,
                ingested_gb_per_month,
                ingestion_cost,
                total_cost,
            )

            return [
                LineItem(
                    usage_type=regional("TimedStorage-ByteHrs", region),
                    operation="PutLogEvents",
                    unit="GB-Mo",
                    quantity=Decimal(str(stored_gb)) / Decimal("730"),
                    rate=Decimal(str(storage_per_gb_month)),
                    product_attributes={"region": region},
                    # TimedStorage-ByteHrs is shared with S3 and DynamoDB.
                    meter="Log Storage",
                ),
                LineItem(
                    usage_type=regional("DataProcessing-Bytes", region),
                    operation="PutLogEvents",
                    unit="GB",
                    quantity=Decimal(str(ingested_gb_per_month)) / Decimal("730"),
                    rate=Decimal(str(ingestion_per_gb)),
                    product_attributes={"region": region},
                ),
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating CloudWatch Logs price in %s: %s. Using default.",
                region,
                e,
            )
            self._record_fallback(
                "cloudwatchlogs",
                region,
                "ingestion_per_gb",
                DEFAULT_INGESTION_PER_GB,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        storage_cost = (DEFAULT_STORAGE_PER_GB_MONTH * stored_gb) / HOURS_PER_MONTH
        ingestion_cost = (DEFAULT_INGESTION_PER_GB * ingested_gb_per_month) / HOURS_PER_MONTH
        return [
            LineItem(
                usage_type=regional("TimedStorage-ByteHrs", region),
                operation="PutLogEvents",
                unit="GB-Mo",
                quantity=Decimal(str(stored_gb)) / Decimal("730"),
                rate=Decimal(str(DEFAULT_STORAGE_PER_GB_MONTH)),
                product_attributes={"region": region},
                meter="Log Storage",
            ),
            LineItem(
                usage_type=regional("DataProcessing-Bytes", region),
                operation="PutLogEvents",
                unit="GB",
                quantity=Decimal(str(ingested_gb_per_month)) / Decimal("730"),
                rate=Decimal(str(DEFAULT_INGESTION_PER_GB)),
                product_attributes={"region": region},
            ),
        ]

    def get_cloudwatchlogs_hourly_price(
        self,
        stored_gb: float,
        ingested_gb_per_month: float,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for CloudWatch Logs."""
        return _sum_line_items(
            self.price_cloudwatchlogs(
                stored_gb=stored_gb,
                ingested_gb_per_month=ingested_gb_per_month,
                region=region,
            )
        )

    def price_cloudwatch_metrics(
        self,
        metric_count: int,
        monthly_requests: int = 0,
        monthly_metrics_requested: int = 0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a group of CloudWatch custom metrics.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            metric_count: Custom metrics stored, each prorated hourly from its monthly price.
            monthly_requests: PutMetricData requests per month.
            monthly_metrics_requested: Metrics requested through GetMetricData per month.
            region: AWS region (default "us-east-1").

        Returns:
            One line item per meter the group uses. A rate missing from the pricing file is
            recorded as a fallback and bills nothing.
        """
        return list(
            self._price_cloudwatch_metrics_cache(
                metric_count, monthly_requests, monthly_metrics_requested, region
            )
        )

    def _price_cloudwatch_metrics_uncached(
        self,
        metric_count: int,
        monthly_requests: int,
        monthly_metrics_requested: int,
        region: str,
    ) -> list[LineItem]:
        """Price a custom metric group; see :meth:`price_cloudwatch_metrics`."""
        items: list[LineItem] = []
        if metric_count:
            rate = self._lookup(
                "cloudwatch", region, "custom_metrics", "per_metric_month", default=0.0
            )
            items.append(
                LineItem(
                    usage_type=regional("CW:MetricMonitorUsage", region),
                    operation="MetricStorage",
                    unit="Metrics",
                    quantity=Decimal(metric_count) / Decimal("730"),
                    rate=Decimal(str(rate)),
                    product_attributes={"region": region},
                    meter="Custom Metrics",
                    tiers=self._volume_tiers(
                        "cloudwatch", region, "custom_metrics", "per_metric_month_above"
                    ),
                )
            )
        if monthly_requests:
            rate = self._lookup(
                "cloudwatch", region, "api_requests", "requests_per_thousand", default=0.0
            )
            items.append(
                LineItem(
                    usage_type=regional("CW:Requests", region),
                    operation="PutMetricData",
                    unit="Requests",
                    quantity=Decimal(monthly_requests) / Decimal("730"),
                    rate=Decimal(str(rate)) / Decimal("1000"),
                    product_attributes={"region": region},
                    meter="API Requests",
                )
            )
        if monthly_metrics_requested:
            rate = self._lookup(
                "cloudwatch",
                region,
                "api_requests",
                "get_metric_data_per_thousand_metrics",
                default=0.0,
            )
            items.append(
                LineItem(
                    usage_type=regional("CW:GMD-Metrics", region),
                    operation="GetMetricData",
                    unit="Metrics",
                    quantity=Decimal(monthly_metrics_requested) / Decimal("730"),
                    rate=Decimal(str(rate)) / Decimal("1000"),
                    product_attributes={"region": region},
                    meter="Metrics Requested",
                )
            )
        return items

    def price_cloudwatch_alarm(
        self, alarm_type: str, metric_count: int = 1, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for a CloudWatch alarm.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            alarm_type: ``"standard"``, ``"high_resolution"`` or ``"composite"``.
            metric_count: Metrics a standard or high-resolution alarm evaluates, each billed
                as one alarm. A composite alarm is billed once.
            region: AWS region (default "us-east-1").

        Returns:
            The alarm's line item. A rate missing from the pricing file is recorded as a
            fallback and bills nothing.
        """
        return list(self._price_cloudwatch_alarm_cache(alarm_type, metric_count, region))

    def _price_cloudwatch_alarm_uncached(
        self, alarm_type: str, metric_count: int, region: str
    ) -> list[LineItem]:
        """Price a CloudWatch alarm; see :meth:`price_cloudwatch_alarm`."""
        billed_alarms = metric_count
        if alarm_type == "composite":
            usage_type = "CW:CompositeAlarmMonitorUsage"
            rate = self._lookup("cloudwatch", region, "alarms", "composite_per_month", default=0.0)
            billed_alarms = 1
        elif alarm_type == "high_resolution":
            usage_type = "CW:HighResAlarmMonitorUsage"
            rate = self._lookup(
                "cloudwatch", region, "alarms", "high_resolution_per_month", default=0.0
            )
        else:
            usage_type = "CW:AlarmMonitorUsage"
            rate = self._lookup("cloudwatch", region, "alarms", "standard_per_month", default=0.0)
        return [
            LineItem(
                usage_type=regional(usage_type, region),
                operation="Unknown",
                unit="Alarms",
                quantity=Decimal(billed_alarms) / Decimal("730"),
                rate=Decimal(str(rate)),
                product_attributes={"region": region, "alarm_type": alarm_type},
                meter="Alarms",
            )
        ]

    def price_cloudwatch_dashboard(self, metric_count: int = 100) -> list[LineItem]:
        """Get structured line items for a CloudWatch dashboard, priced alike in every region.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            metric_count: Metrics the dashboard shows. AWS meters a dashboard with up to
                :data:`CLOUDWATCH_BASIC_DASHBOARD_METRICS` under a usage type of its own.

        Returns:
            The dashboard's line item. A rate missing from the pricing file is recorded as a
            fallback and bills nothing.
        """
        return list(self._price_cloudwatch_dashboard_cache(metric_count))

    def _price_cloudwatch_dashboard_uncached(self, metric_count: int) -> list[LineItem]:
        """Price a CloudWatch dashboard; see :meth:`price_cloudwatch_dashboard`."""
        found, reason, rate = self._traverse_root("global", "cloudwatch", "dashboard_per_month")
        if not found or not _is_price(rate):
            self._record_fallback(
                "global",
                "*",
                "cloudwatch.dashboard_per_month",
                0.0,
                reason=f"invalid value: {rate!r}" if found else reason,
            )
            rate = 0.0
        basic = metric_count <= CLOUDWATCH_BASIC_DASHBOARD_METRICS
        return [
            LineItem(
                usage_type="DashboardsUsageHour-Basic" if basic else "DashboardsUsageHour",
                operation="DashboardHour",
                unit="Dashboards",
                quantity=Decimal("1") / Decimal("730"),
                rate=Decimal(str(rate)),
                product_attributes={},
                meter="Dashboards",
            )
        ]

    def price_cloudfront(
        self,
        monthly_requests: int,
        data_transfer_gb: float,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a CloudFront distribution.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_cloudfront_cache(monthly_requests, data_transfer_gb, region))

    def _price_cloudfront_uncached(
        self,
        monthly_requests: int,
        data_transfer_gb: float,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a CloudFront distribution.

        Calculates CloudFront cost based on:
        - Requests: Per 10,000 HTTP/HTTPS requests
        - Data transfer: Per GB transferred out, at the first tier's rate with the later
          monthly volume tiers on the line item (see :mod:`curgen.usage_tiers`)

        Pricing (us-east-1):
        - Requests: $0.01 per 10,000 HTTPS requests
        - Data transfer first 10TB: $0.085/GB

        Args:
            monthly_requests: Estimated monthly HTTP/HTTPS requests.
            data_transfer_gb: Estimated monthly data transfer in GB.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this CloudFront distribution.
        """
        # Default pricing
        DEFAULT_REQUESTS_PER_10000 = 0.01
        DEFAULT_DATA_TRANSFER_PER_GB = 0.085

        try:
            # Get request pricing
            requests_per_10000 = float(
                self._lookup(
                    "cloudfront", region, "requests_per_10000", default=DEFAULT_REQUESTS_PER_10000
                )
            )

            first_tier_per_gb = float(
                self._lookup(
                    "cloudfront",
                    region,
                    "data_transfer_first_10tb_per_gb",
                    default=DEFAULT_DATA_TRANSFER_PER_GB,
                )
            )

            requests_item = self._cloudfront_requests_line_item(
                monthly_requests, requests_per_10000, region
            )
            data_transfer_item = self._cloudfront_data_transfer_line_item(
                data_transfer_gb,
                first_tier_per_gb,
                region,
                self._cloudfront_data_transfer_tiers(region),
            )

            logger.debug(
                "CloudFront hourly cost in %s: requests=%d ($%.6f), "
                "data_transfer=%.2fGB ($%.6f), total=$%.6f",
                region,
                monthly_requests,
                float(requests_item.cost),
                data_transfer_gb,
                float(data_transfer_item.cost),
                float(requests_item.cost + data_transfer_item.cost),
            )

            return [requests_item, data_transfer_item]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating CloudFront price in %s: %s. Using default.",
                region,
                e,
            )
            self._record_fallback(
                "cloudfront",
                region,
                "requests_per_10000",
                DEFAULT_REQUESTS_PER_10000,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation (flat, non-tiered pricing)
        return [
            self._cloudfront_requests_line_item(
                monthly_requests, DEFAULT_REQUESTS_PER_10000, region
            ),
            self._cloudfront_data_transfer_line_item(
                data_transfer_gb, DEFAULT_DATA_TRANSFER_PER_GB, region
            ),
        ]

    def _cloudfront_requests_line_item(
        self,
        monthly_requests: int,
        requests_per_10000: float,
        region: str,
    ) -> LineItem:
        """Build the CloudFront requests LineItem as an hourly-equivalent quantity."""
        HOURS_PER_MONTH = Decimal("730")
        hourly_requests = Decimal(str(monthly_requests)) / HOURS_PER_MONTH
        per_request_rate = Decimal(str(requests_per_10000)) / Decimal("10000")
        return LineItem(
            usage_type=f"{_cloudfront_edge_prefix(region)}-Requests-Tier2-HTTPS",
            operation="GET",
            unit="Requests",
            quantity=hourly_requests,
            rate=per_request_rate,
            product_attributes={
                "region": _cloudfront_geography_region(region),
                "service": "cloudfront",
            },
        )

    def _cloudfront_data_transfer_line_item(
        self,
        data_transfer_gb: float,
        first_tier_per_gb: float,
        region: str,
        tiers: tuple[VolumeTier, ...] = (),
    ) -> LineItem:
        """Build the CloudFront data transfer LineItem at the first tier's rate.

        Quantity is the hourly-equivalent GB (monthly GB / 730). Which tier an hour is
        billed at depends on the whole payer's month so far, so
        :mod:`curgen.usage_tiers` applies ``tiers`` later.
        """
        return LineItem(
            usage_type=f"{_cloudfront_edge_prefix(region)}-DataTransfer-Out-Bytes",
            operation="GET",
            unit="GB",
            quantity=Decimal(str(data_transfer_gb)) / Decimal("730"),
            rate=Decimal(str(first_tier_per_gb)),
            product_attributes={
                "region": _cloudfront_geography_region(region),
                "service": "cloudfront",
            },
            tiers=tiers,
        )

    def _cloudfront_data_transfer_tiers(self, region: str) -> tuple[VolumeTier, ...]:
        """Return CloudFront's data transfer tiers after the first."""
        tiers: list[VolumeTier] = []
        for above_gb, key in _CLOUDFRONT_DATA_TRANSFER_TIERS:
            found, _, rate = self._traverse("cloudfront", region, key)
            if not found:
                break
            if self._is_tier_rate("cloudfront", region, key, rate):
                tiers.append(VolumeTier(Decimal(above_gb), Decimal(str(rate))))
        return tuple(tiers)

    def _is_tier_rate(self, service: str, region: str, key_path: str, rate: Any) -> bool:
        """Return whether a volume tier's rate is a number, recording a fallback if not.

        Without its rate a tier is left out, so its usage bills at the tier before it.
        """
        if _is_price(rate):
            return True
        self._record_fallback(
            service,
            region,
            key_path,
            "the previous tier's rate",
            reason=f"invalid value: {rate!r}",
        )
        return False

    def _volume_tiers(
        self, service: str, region: str, *path: str, per: int = 1
    ) -> tuple[VolumeTier, ...]:
        """Read a meter's monthly volume tiers after the first.

        A pricing file without tiers bills every unit at the first tier's rate. That is a
        complete price, not a missing one, so it is not recorded as a fallback.

        Args:
            service: The service's key in the artifact.
            region: The AWS region.
            *path: Path of the ``*_above`` object, which maps the quantity a tier starts at
                to its rate.
            per: How many units one published rate covers.

        Returns:
            The tiers in ascending order, with rates per single unit.
        """
        found, _, node = self._traverse(service, region, *path)
        if not found:
            return ()
        return tuple(
            VolumeTier(Decimal(above), Decimal(str(rate)) / per)
            for above, rate in sorted(node.items(), key=lambda entry: int(entry[0]))
            if self._is_tier_rate(service, region, ".".join((*path, above)), rate)
        )

    def get_cloudfront_hourly_price(
        self,
        monthly_requests: int,
        data_transfer_gb: float,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for a CloudFront distribution."""
        return _sum_line_items(
            self.price_cloudfront(
                monthly_requests=monthly_requests,
                data_transfer_gb=data_transfer_gb,
                region=region,
            )
        )

    def price_kms(
        self,
        key_spec: str,
        monthly_requests: int,
        region: str = "us-east-1",
        key_manager: str = "CUSTOMER",
    ) -> list[LineItem]:
        """Get structured line items for a KMS key.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_kms_cache(key_spec, monthly_requests, region, key_manager))

    def _price_kms_uncached(
        self,
        key_spec: str,
        monthly_requests: int,
        region: str = "us-east-1",
        key_manager: str = "CUSTOMER",
    ) -> list[LineItem]:
        """Get structured line items for a KMS key.

        Calculates KMS cost based on:
        - Key charge: $1.00 per month per key (converted to hourly)
        - Request charge: $0.03 per 10,000 symmetric requests or
          $0.15 per 10,000 asymmetric requests

        Note: AWS managed keys have no key charge (only request charges).
        Customer managed keys are billed at $1.00/month.

        Args:
            key_spec: Key specification (SYMMETRIC_DEFAULT, RSA_2048, RSA_4096, ECC_NIST_P256).
            monthly_requests: Estimated monthly API requests for cost calculation.
            region: AWS region (default "us-east-1").
            key_manager: Key manager, "CUSTOMER" (default) or "AWS". AWS managed
                keys return only the request line item.

        Returns:
            List of LineItem objects for this KMS key.
        """
        # Default pricing
        DEFAULT_KEY_PER_MONTH = 1.00
        DEFAULT_SYMMETRIC_REQUESTS_PER_10000 = 0.03
        DEFAULT_ASYMMETRIC_REQUESTS_PER_10000 = 0.15

        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = 730.0

        # Determine if key uses asymmetric pricing
        is_asymmetric = key_spec in ("RSA_2048", "RSA_4096", "ECC_NIST_P256")
        is_aws_managed = key_manager == "AWS"

        try:
            # An AWS managed key has no monthly fee, so a missing key price does not matter.
            key_per_month = (
                0.0
                if is_aws_managed
                else self._lookup("kms", region, "key_per_month", default=DEFAULT_KEY_PER_MONTH)
            )

            if is_asymmetric:
                requests_per_10000 = self._lookup(
                    "kms",
                    region,
                    "asymmetric_requests_per_10000",
                    default=DEFAULT_ASYMMETRIC_REQUESTS_PER_10000,
                )
            else:
                requests_per_10000 = self._lookup(
                    "kms",
                    region,
                    "requests_per_10000",
                    default=DEFAULT_SYMMETRIC_REQUESTS_PER_10000,
                )

            # Calculate key hourly cost (monthly charge / hours per month)
            key_hourly_cost = float(key_per_month) / HOURS_PER_MONTH

            # Calculate request cost (monthly requests / 10000 * price per 10000 / hours per month)
            request_monthly_cost = (monthly_requests / 10000.0) * float(requests_per_10000)
            request_hourly_cost = request_monthly_cost / HOURS_PER_MONTH

            total_cost = key_hourly_cost + request_hourly_cost

            logger.debug(
                "KMS hourly cost for %s key with %d monthly requests: "
                "key=$%.6f, requests=$%.6f, total=$%.6f",
                key_spec,
                monthly_requests,
                key_hourly_cost,
                request_hourly_cost,
                total_cost,
            )

            items = [
                LineItem(
                    usage_type=region_name("KMS-Keys", region),
                    operation="GenerateDataKey",
                    unit="Keys",
                    quantity=Decimal("1") / Decimal("730"),
                    rate=Decimal(str(key_per_month)),
                    product_attributes={"region": region, "key_spec": key_spec},
                ),
                LineItem(
                    usage_type=region_name(
                        "KMS-Requests-Asymmetric" if is_asymmetric else "KMS-Requests", region
                    ),
                    operation="GenerateDataKey",
                    unit="Requests",
                    quantity=Decimal(monthly_requests) / Decimal("730"),
                    rate=Decimal(str(requests_per_10000)) / Decimal("10000"),
                    product_attributes={"region": region, "key_spec": key_spec},
                ),
            ]
            return items[1:] if is_aws_managed else items

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating KMS price for %s in %s: %s. Using default.",
                key_spec,
                region,
                e,
            )
            if not is_aws_managed:
                self._record_fallback(
                    "kms",
                    region,
                    "key_per_month",
                    DEFAULT_KEY_PER_MONTH,
                    reason=f"invalid value: {e}",
                )

        # Default fallback calculation
        if is_asymmetric:
            requests_per_10000 = DEFAULT_ASYMMETRIC_REQUESTS_PER_10000
        else:
            requests_per_10000 = DEFAULT_SYMMETRIC_REQUESTS_PER_10000

        key_hourly_cost = DEFAULT_KEY_PER_MONTH / HOURS_PER_MONTH

        request_monthly_cost = (monthly_requests / 10000.0) * requests_per_10000
        request_hourly_cost = request_monthly_cost / HOURS_PER_MONTH

        items = [
            LineItem(
                usage_type=region_name("KMS-Keys", region),
                operation="GenerateDataKey",
                unit="Keys",
                quantity=Decimal("1") / Decimal("730"),
                rate=Decimal(str(DEFAULT_KEY_PER_MONTH)),
                product_attributes={"region": region, "key_spec": key_spec},
            ),
            LineItem(
                usage_type=region_name(
                    "KMS-Requests-Asymmetric" if is_asymmetric else "KMS-Requests", region
                ),
                operation="GenerateDataKey",
                unit="Requests",
                quantity=Decimal(monthly_requests) / Decimal("730"),
                rate=Decimal(str(requests_per_10000)) / Decimal("10000"),
                product_attributes={"region": region, "key_spec": key_spec},
            ),
        ]
        return items[1:] if is_aws_managed else items

    def get_kms_hourly_price(
        self,
        key_spec: str,
        monthly_requests: int,
        region: str = "us-east-1",
        key_manager: str = "CUSTOMER",
    ) -> float:
        """Get the hourly price for a KMS key."""
        return _sum_line_items(
            self.price_kms(
                key_spec=key_spec,
                monthly_requests=monthly_requests,
                region=region,
                key_manager=key_manager,
            )
        )

    def price_apigateway(
        self,
        api_type: str,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an API Gateway API.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_apigateway_cache(api_type, monthly_requests, region))

    def _price_apigateway_uncached(
        self,
        api_type: str,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for an API Gateway API.

        Calculates API Gateway cost based on:
        - API type: REST, HTTP, or WEBSOCKET
        - Monthly requests (first million free for HTTP APIs)

        Pricing (us-east-1):
        - REST API: $3.50 per million requests
        - HTTP API: $1.00 per million requests (first million free)
        - WebSocket API: $1.00 per million messages + $0.25 per million connection minutes

        Note: For simulation purposes, we don't apply free tier for HTTP APIs
        to get consistent cost attribution per API.

        Args:
            api_type: Type of API (REST, HTTP, WEBSOCKET).
            monthly_requests: Estimated monthly API requests.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this API Gateway API.
        """
        # Default pricing per million requests
        DEFAULT_REST_PRICE = 3.50
        DEFAULT_HTTP_PRICE = 1.00
        DEFAULT_WEBSOCKET_MESSAGE_PRICE = 1.00
        DEFAULT_WEBSOCKET_CONNECTION_PRICE = 0.25

        try:
            # Calculate based on API type
            if api_type == "WEBSOCKET":
                # For WebSocket, we charge for messages and connection minutes
                # Simplified: assume monthly_requests = messages
                # Connection minutes estimated as 10% of messages (connections held for ~1min avg)
                messages_per_million = self._lookup(
                    "apigateway",
                    region,
                    api_type,
                    "messages_per_million",
                    default=DEFAULT_WEBSOCKET_MESSAGE_PRICE,
                )
                connection_minutes_per_million = self._lookup(
                    "apigateway",
                    region,
                    api_type,
                    "connection_minutes_per_million",
                    default=DEFAULT_WEBSOCKET_CONNECTION_PRICE,
                )

                logger.debug(
                    "API Gateway WEBSOCKET line items for %d monthly messages",
                    monthly_requests,
                )

                return [
                    LineItem(
                        usage_type=always_short("ApiGatewayMessage", region),
                        operation="ApiGatewayWebSocket",
                        unit="Requests",
                        quantity=Decimal(monthly_requests) / Decimal("730"),
                        rate=Decimal(str(messages_per_million)) / Decimal("1000000"),
                        product_attributes={"region": region, "api_type": api_type},
                        tiers=self._volume_tiers(
                            "apigateway",
                            region,
                            api_type,
                            "messages_per_million_above",
                            per=1_000_000,
                        ),
                    ),
                    LineItem(
                        usage_type=always_short("ApiGatewayMinute", region),
                        operation="ApiGatewayWebSocket",
                        unit="Minutes",
                        quantity=(Decimal(monthly_requests) * Decimal("0.1")) / Decimal("730"),
                        rate=Decimal(str(connection_minutes_per_million)) / Decimal("1000000"),
                        product_attributes={"region": region, "api_type": api_type},
                    ),
                ]

            # REST, HTTP, and any unknown api_type default to REST-shaped pricing.
            default_price_per_million = (
                DEFAULT_HTTP_PRICE if api_type == "HTTP" else DEFAULT_REST_PRICE
            )
            price_per_million = self._lookup(
                "apigateway",
                region,
                api_type,
                "requests_per_million",
                default=default_price_per_million,
            )

            logger.debug(
                "API Gateway %s line item for %d monthly requests",
                api_type,
                monthly_requests,
            )

            return [
                LineItem(
                    usage_type=always_short(
                        "ApiGatewayHttpRequest" if api_type == "HTTP" else "ApiGatewayRequest",
                        region,
                    ),
                    operation=("ApiGatewayHttpApi" if api_type == "HTTP" else "ApiGatewayRequest"),
                    unit="Requests",
                    quantity=Decimal(monthly_requests) / Decimal("730"),
                    rate=Decimal(str(price_per_million)) / Decimal("1000000"),
                    product_attributes={"region": region, "api_type": api_type},
                    tiers=self._volume_tiers(
                        "apigateway",
                        region,
                        api_type,
                        "requests_per_million_above",
                        per=1_000_000,
                    ),
                )
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating API Gateway price for %s API in %s: %s. Using default.",
                api_type,
                region,
                e,
            )
            fallback_default = (
                DEFAULT_WEBSOCKET_MESSAGE_PRICE if api_type == "WEBSOCKET" else DEFAULT_REST_PRICE
            )
            self._record_fallback(
                "apigateway",
                region,
                f"{api_type}.requests_per_million",
                fallback_default,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        if api_type == "REST":
            price_per_million = DEFAULT_REST_PRICE
        elif api_type == "HTTP":
            price_per_million = DEFAULT_HTTP_PRICE
        elif api_type == "WEBSOCKET":
            # Simplified: use message price only (no connection-minutes fallback)
            price_per_million = DEFAULT_WEBSOCKET_MESSAGE_PRICE
        else:
            price_per_million = DEFAULT_REST_PRICE

        usage_type = always_short(
            "ApiGatewayMessage"
            if api_type == "WEBSOCKET"
            else ("ApiGatewayHttpRequest" if api_type == "HTTP" else "ApiGatewayRequest"),
            region,
        )
        return [
            LineItem(
                usage_type=usage_type,
                operation={
                    "HTTP": "ApiGatewayHttpApi",
                    "WEBSOCKET": "ApiGatewayWebSocket",
                }.get(api_type, "ApiGatewayRequest"),
                unit="Requests",
                quantity=Decimal(monthly_requests) / Decimal("730"),
                rate=Decimal(str(price_per_million)) / Decimal("1000000"),
                product_attributes={"region": region, "api_type": api_type},
            )
        ]

    def get_apigateway_hourly_price(
        self,
        api_type: str,
        monthly_requests: int,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an API Gateway API."""
        return _sum_line_items(
            self.price_apigateway(
                api_type=api_type,
                monthly_requests=monthly_requests,
                region=region,
            )
        )

    def price_public_ipv4(
        self, address_status: str = "in_use", region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for one hour of a public IPv4 address.

        AWS meters an address in use and an idle one under different usage types. The
        operation is the one an Elastic IP address reports in each state:
        https://aws.amazon.com/blogs/networking-and-content-delivery/identify-and-optimize-public-ipv4-address-usage-on-aws/

        Args:
            address_status: ``in_use`` or ``idle``.
            region: AWS region.

        Returns:
            A single address-hour item.
        """
        return list(self._price_public_ipv4_cache(address_status, region))

    def _price_public_ipv4_uncached(self, address_status: str, region: str) -> list[LineItem]:
        """Price an address; see :meth:`price_public_ipv4`."""
        if address_status == "idle":
            usage, operation = "PublicIPv4:IdleAddress", "AllocateAddressVPC"
            rate = self._lookup("vpc", region, "public_ipv4", "idle_hourly_price", default=0.0)
        else:
            usage, operation = "PublicIPv4:InUseAddress", "AssociateAddressVPC"
            rate = self._lookup("vpc", region, "public_ipv4", "in_use_hourly_price", default=0.0)
        return [
            LineItem(
                usage_type=always_short(usage, region),
                operation=operation,
                unit="Hrs",
                quantity=Decimal("1"),
                rate=_decimal_rate(rate),
                product_attributes={"region": region, "service": "vpc"},
            )
        ]

    def get_public_ipv4_hourly_price(
        self, address_status: str = "in_use", region: str = "us-east-1"
    ) -> float:
        """Get the hourly price for a public IPv4 address."""
        return _sum_line_items(self.price_public_ipv4(address_status, region))

    def price_vpc_endpoint(
        self,
        availability_zone_count: int = 1,
        gb_per_hour: float = 0.0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for one hour of an interface VPC endpoint.

        AWS bills an endpoint-hour for each Availability Zone it is in, and the data it
        processes by monthly volume: https://aws.amazon.com/privatelink/pricing/

        Args:
            availability_zone_count: Availability Zones the endpoint is in.
            gb_per_hour: GB processed in the hour.
            region: AWS region.

        Returns:
            An endpoint-hours item and a data-processing item at the first volume tier.
        """
        return list(self._price_vpc_endpoint_cache(availability_zone_count, gb_per_hour, region))

    def _price_vpc_endpoint_uncached(
        self, availability_zone_count: int, gb_per_hour: float, region: str
    ) -> list[LineItem]:
        """Price an endpoint; see :meth:`price_vpc_endpoint`."""
        hourly_rate = self._lookup("vpc", region, "interface_endpoint", "hourly_price", default=0.0)
        data_rate = self._lookup(
            "vpc", region, "interface_endpoint", "data_processing_per_gb", default=0.0
        )
        return [
            LineItem(
                usage_type=always_short("VpcEndpoint-Hours", region),
                operation="VpcEndpoint",
                unit="Hrs",
                quantity=Decimal(availability_zone_count),
                rate=_decimal_rate(hourly_rate),
                product_attributes={"region": region, "service": "vpc"},
            ),
            LineItem(
                usage_type=always_short("VpcEndpoint-Bytes", region),
                operation="VpcEndpoint",
                unit="GB",
                quantity=Decimal(str(gb_per_hour)),
                rate=_decimal_rate(data_rate),
                product_attributes={"region": region, "service": "vpc"},
                tiers=self._volume_tiers(
                    "vpc", region, "interface_endpoint", "data_processing_per_gb_above"
                ),
            ),
        ]

    def get_vpc_endpoint_hourly_price(
        self,
        availability_zone_count: int = 1,
        gb_per_hour: float = 0.0,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for an interface VPC endpoint."""
        return _sum_line_items(
            self.price_vpc_endpoint(availability_zone_count, gb_per_hour, region)
        )

    def price_transit_gateway_attachment(
        self, gb_per_hour: float = 0.0, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for one hour of a Transit Gateway VPC attachment.

        AWS bills the attachment-hour and the data the attached VPC sends:
        https://aws.amazon.com/transit-gateway/pricing/

        Args:
            gb_per_hour: GB the VPC sends into the Transit Gateway in the hour.
            region: AWS region.

        Returns:
            An attachment-hour item and a data-processing item.
        """
        return list(self._price_transit_gateway_attachment_cache(gb_per_hour, region))

    def _price_transit_gateway_attachment_uncached(
        self, gb_per_hour: float, region: str
    ) -> list[LineItem]:
        """Price an attachment; see :meth:`price_transit_gateway_attachment`."""
        hourly_rate = self._lookup(
            "vpc", region, "transit_gateway", "attachment_hourly_price", default=0.0
        )
        data_rate = self._lookup(
            "vpc", region, "transit_gateway", "data_processing_per_gb", default=0.0
        )
        return [
            LineItem(
                usage_type=always_short("TransitGateway-Hours", region),
                operation="TransitGatewayVPC",
                unit="hour",
                quantity=Decimal("1"),
                rate=_decimal_rate(hourly_rate),
                product_attributes={"region": region, "service": "vpc"},
            ),
            LineItem(
                usage_type=always_short("TransitGateway-Bytes", region),
                operation="TransitGatewayVPC",
                unit="GigaBytes",
                quantity=Decimal(str(gb_per_hour)),
                rate=_decimal_rate(data_rate),
                product_attributes={"region": region, "service": "vpc"},
            ),
        ]

    def get_transit_gateway_attachment_hourly_price(
        self, gb_per_hour: float = 0.0, region: str = "us-east-1"
    ) -> float:
        """Get the hourly price for a Transit Gateway VPC attachment."""
        return _sum_line_items(self.price_transit_gateway_attachment(gb_per_hour, region))

    def price_secretsmanager(
        self,
        monthly_api_calls: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a Secrets Manager secret.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.
        """
        return list(self._price_secretsmanager_cache(monthly_api_calls, region))

    def _price_secretsmanager_uncached(
        self,
        monthly_api_calls: int,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for a Secrets Manager secret.

        Calculates Secrets Manager cost based on:
        - Secret storage: $0.40/secret-month
        - API calls: $0.05/10,000 API calls

        Pricing (us-east-1):
        - Secret: $0.40 per secret per month
        - API calls: $0.05 per 10,000 API calls

        Args:
            monthly_api_calls: Estimated monthly API calls.
            region: AWS region (default "us-east-1").

        Returns:
            List of LineItem objects for this Secrets Manager secret.
        """
        # Default pricing
        DEFAULT_SECRET_PER_MONTH = 0.40
        DEFAULT_API_CALLS_PER_10000 = 0.05

        # Hours per month for converting monthly to hourly
        HOURS_PER_MONTH = 730.0

        try:
            secret_per_month = self._lookup(
                "secretsmanager", region, "secret_per_month", default=DEFAULT_SECRET_PER_MONTH
            )
            api_calls_per_10000 = self._lookup(
                "secretsmanager",
                region,
                "api_calls_per_10000",
                default=DEFAULT_API_CALLS_PER_10000,
            )

            # Calculate secret storage cost (hourly from monthly)
            secret_cost = float(secret_per_month) / HOURS_PER_MONTH

            # Calculate API call cost (hourly from monthly estimate)
            api_call_units = monthly_api_calls / 10000.0
            monthly_api_cost = api_call_units * float(api_calls_per_10000)
            api_cost = monthly_api_cost / HOURS_PER_MONTH

            total_cost = secret_cost + api_cost

            logger.debug(
                "Secrets Manager hourly cost with %d monthly API calls: "
                "secret=$%.6f, api=$%.6f, total=$%.6f",
                monthly_api_calls,
                secret_cost,
                api_cost,
                total_cost,
            )

            return [
                LineItem(
                    usage_type=always_short("AWSSecretsManager-Secrets", region),
                    operation="GetSecretValue",
                    unit="Secrets",
                    quantity=Decimal("1") / Decimal("730"),
                    rate=Decimal(str(secret_per_month)),
                    product_attributes={"region": region},
                ),
                LineItem(
                    usage_type=always_short("AWSSecretsManagerAPIRequest", region),
                    operation="GetSecretValue",
                    unit="API Requests",
                    quantity=Decimal(monthly_api_calls) / Decimal("730"),
                    rate=Decimal(str(api_calls_per_10000)) / Decimal("10000"),
                    product_attributes={"region": region},
                ),
            ]

        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                "Error calculating Secrets Manager price in %s: %s. Using default.",
                region,
                e,
            )
            self._record_fallback(
                "secretsmanager",
                region,
                "secret_per_month",
                DEFAULT_SECRET_PER_MONTH,
                reason=f"invalid value: {e}",
            )

        # Default fallback calculation
        secret_cost = DEFAULT_SECRET_PER_MONTH / HOURS_PER_MONTH
        api_cost = (monthly_api_calls / 10000.0 * DEFAULT_API_CALLS_PER_10000) / HOURS_PER_MONTH
        return [
            LineItem(
                usage_type=always_short("AWSSecretsManager-Secrets", region),
                operation="GetSecretValue",
                unit="Secrets",
                quantity=Decimal("1") / Decimal("730"),
                rate=Decimal(str(DEFAULT_SECRET_PER_MONTH)),
                product_attributes={"region": region},
            ),
            LineItem(
                usage_type=always_short("AWSSecretsManagerAPIRequest", region),
                operation="GetSecretValue",
                unit="API Requests",
                quantity=Decimal(monthly_api_calls) / Decimal("730"),
                rate=Decimal(str(DEFAULT_API_CALLS_PER_10000)) / Decimal("10000"),
                product_attributes={"region": region},
            ),
        ]

    def get_secretsmanager_hourly_price(
        self,
        monthly_api_calls: int,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for a Secrets Manager secret."""
        return _sum_line_items(
            self.price_secretsmanager(
                monthly_api_calls=monthly_api_calls,
                region=region,
            )
        )

    def price_athena_workgroup(
        self, monthly_tb_scanned: float, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for the SQL queries of an Athena workgroup.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            monthly_tb_scanned: Terabytes the queries scan in a 730-hour month.
            region: AWS region.

        Returns:
            One line item for an hour's share of the data scanned.
        """
        return list(self._price_athena_workgroup_cache(monthly_tb_scanned, region))

    def _price_athena_workgroup_uncached(
        self, monthly_tb_scanned: float, region: str
    ) -> list[LineItem]:
        """Uncached implementation of price_athena_workgroup."""
        rate = self._lookup(
            "athena", region, "data_scanned_per_tb", default=DEFAULT_ATHENA_PRICE_PER_TB
        )
        return [
            LineItem(
                usage_type=always_short("DataScannedInTB", region),
                # AWS's price list leaves the operation blank on both Athena meters.
                operation="",
                unit="Terabytes",
                quantity=Decimal(str(monthly_tb_scanned)) / Decimal("730"),
                rate=Decimal(str(rate)),
                product_attributes={"region": region},
                meter="Data Scanned",
            )
        ]

    def get_athena_workgroup_hourly_price(
        self, monthly_tb_scanned: float, region: str = "us-east-1"
    ) -> float:
        """Get the hourly price of an Athena workgroup's queries."""
        return _sum_line_items(self.price_athena_workgroup(monthly_tb_scanned, region))

    def price_athena_capacity_reservation(
        self, dpus: int, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for an active Athena capacity reservation.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            dpus: Reserved data processing units.
            region: AWS region.

        Returns:
            One line item for an hour of the reserved DPUs.
        """
        return list(self._price_athena_capacity_reservation_cache(dpus, region))

    def _price_athena_capacity_reservation_uncached(self, dpus: int, region: str) -> list[LineItem]:
        """Uncached implementation of price_athena_capacity_reservation."""
        rate = self._lookup(
            "athena",
            region,
            "capacity_per_dpu_hour",
            default=DEFAULT_ATHENA_CAPACITY_PRICE_PER_DPU_HOUR,
        )
        return [
            LineItem(
                usage_type=always_short("ReservedCapacityInDPUHours", region),
                operation="",
                unit="DPU-Hour",
                quantity=Decimal(dpus),
                rate=Decimal(str(rate)),
                product_attributes={"region": region},
                meter="Reserved Capacity",
            )
        ]

    def get_athena_capacity_reservation_hourly_price(
        self, dpus: int, region: str = "us-east-1"
    ) -> float:
        """Get the hourly price of an Athena capacity reservation."""
        return _sum_line_items(self.price_athena_capacity_reservation(dpus, region))

    def price_glue_job(
        self, execution_class: str, dpu_minutes: int, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for an hour in which a Glue Spark job runs.

        The rates are for Glue 5.1 and earlier. Memoized per PricingLoader
        instance; every call returns a defensive copy of the cached list.

        Args:
            execution_class: ``STANDARD`` or ``FLEX``.
            dpu_minutes: DPU-minutes the run uses in the hour.
            region: AWS region.

        Returns:
            One line item for the hour's DPU-hours.
        """
        return list(self._price_glue_job_cache(execution_class, dpu_minutes, region))

    def _price_glue_job_uncached(
        self, execution_class: str, dpu_minutes: int, region: str
    ) -> list[LineItem]:
        """Uncached implementation of price_glue_job."""
        if execution_class == "FLEX":
            rate = self._lookup(
                "glue",
                region,
                "etl_flex_per_dpu_hour",
                default=DEFAULT_GLUE_FLEX_PRICE_PER_DPU_HOUR,
            )
            usage_type, operation, meter = "ETL-Flex-DPU-Hour", "FlexJobrun", "Flex ETL Job Usage"
        else:
            rate = self._lookup(
                "glue", region, "etl_per_dpu_hour", default=DEFAULT_GLUE_ETL_PRICE_PER_DPU_HOUR
            )
            usage_type, operation, meter = "ETL-DPU-Hour", "Jobrun", "ETL Job Usage"
        return [
            LineItem(
                usage_type=always_short(usage_type, region),
                operation=operation,
                unit="DPU-Hour",
                quantity=Decimal(dpu_minutes) / Decimal("60"),
                rate=Decimal(str(rate)),
                product_attributes={"region": region},
                meter=meter,
            )
        ]

    def get_glue_job_hourly_price(
        self, execution_class: str, dpu_minutes: int, region: str = "us-east-1"
    ) -> float:
        """Get the price of one hour of a Glue job's run."""
        return _sum_line_items(self.price_glue_job(execution_class, dpu_minutes, region))

    def price_glue_crawler(self, dpu_minutes: int, region: str = "us-east-1") -> list[LineItem]:
        """Get structured line items for an hour in which a Glue crawler runs.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            dpu_minutes: DPU-minutes the run uses in the hour.
            region: AWS region.

        Returns:
            One line item for the hour's DPU-hours.
        """
        return list(self._price_glue_crawler_cache(dpu_minutes, region))

    def _price_glue_crawler_uncached(self, dpu_minutes: int, region: str) -> list[LineItem]:
        """Uncached implementation of price_glue_crawler."""
        rate = self._lookup(
            "glue", region, "crawler_per_dpu_hour", default=DEFAULT_GLUE_CRAWLER_PRICE_PER_DPU_HOUR
        )
        return [
            LineItem(
                usage_type=always_short("Crawler-DPU-Hour", region),
                operation="CrawlerRun",
                unit="DPU-Hour",
                quantity=Decimal(dpu_minutes) / Decimal("60"),
                rate=Decimal(str(rate)),
                product_attributes={"region": region},
                meter="Crawler Usage",
            )
        ]

    def get_glue_crawler_hourly_price(self, dpu_minutes: int, region: str = "us-east-1") -> float:
        """Get the price of one hour of a Glue crawler's run."""
        return _sum_line_items(self.price_glue_crawler(dpu_minutes, region))

    def price_glue_catalog(
        self, stored_objects: int, monthly_requests: int, region: str = "us-east-1"
    ) -> list[LineItem]:
        """Get structured line items for a Glue Data Catalog.

        AWS gives each account a free million objects and requests a month. Like every
        other free tier, they are not subtracted. Memoized per PricingLoader instance;
        every call returns a defensive copy of the cached list.

        Args:
            stored_objects: Objects stored in the catalog.
            monthly_requests: Requests made in a 730-hour month.
            region: AWS region.

        Returns:
            Line items for an hour's share of the storage and the requests.
        """
        return list(self._price_glue_catalog_cache(stored_objects, monthly_requests, region))

    def _price_glue_catalog_uncached(
        self, stored_objects: int, monthly_requests: int, region: str
    ) -> list[LineItem]:
        """Uncached implementation of price_glue_catalog."""
        storage_rate = self._lookup(
            "glue",
            region,
            "catalog",
            "storage_per_100000_objects_month",
            default=DEFAULT_GLUE_CATALOG_PRICE_PER_100000_OBJECTS,
        )
        request_rate = self._lookup(
            "glue",
            region,
            "catalog",
            "requests_per_million",
            default=DEFAULT_GLUE_CATALOG_PRICE_PER_MILLION_REQUESTS,
        )
        return [
            LineItem(
                usage_type=always_short("Catalog-Storage", region),
                operation="Storage",
                unit="Obj-Month",
                quantity=Decimal(stored_objects) / Decimal("730"),
                rate=Decimal(str(storage_rate)) / Decimal("100000"),
                product_attributes={"region": region},
                meter="Catalog Storage",
            ),
            LineItem(
                usage_type=always_short("Catalog-Request", region),
                operation="Request",
                unit="Request",
                quantity=Decimal(monthly_requests) / Decimal("730"),
                rate=Decimal(str(request_rate)) / Decimal("1000000"),
                product_attributes={"region": region},
                meter="Catalog Requests",
            ),
        ]

    def get_glue_catalog_hourly_price(
        self, stored_objects: int, monthly_requests: int, region: str = "us-east-1"
    ) -> float:
        """Get the hourly price of a Glue Data Catalog."""
        return _sum_line_items(self.price_glue_catalog(stored_objects, monthly_requests, region))

    def price_bedrock(
        self,
        provider: str,
        model: str,
        tier: str = "standard",
        input_tokens_per_hour: int = 0,
        output_tokens_per_hour: int = 0,
        cache_read_tokens_per_hour: int = 0,
        cache_write_tokens_per_hour: int = 0,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Calculate line items for Amazon Bedrock foundation model inference.

        Args:
            provider: Model provider (e.g., 'Amazon', 'Anthropic', 'Meta').
            model: Model name (e.g., 'Nova 2.0 Lite', 'Claude 3 Haiku').
            tier: Pricing tier ('standard', 'batch', 'global_standard', 'global_batch').
            input_tokens_per_hour: Estimated hourly input tokens neither read from
                nor written to the prompt cache (AWS's ``inputTokens``).
            output_tokens_per_hour: Estimated hourly output/generation tokens.
            cache_read_tokens_per_hour: Optional prompt cache read tokens per hour.
            cache_write_tokens_per_hour: Optional prompt cache write tokens per hour.
            region: AWS region.

        Returns:
            List of LineItem objects for token usage.
        """
        cached = self._price_bedrock_cache(
            provider,
            model,
            tier,
            input_tokens_per_hour,
            output_tokens_per_hour,
            cache_read_tokens_per_hour,
            cache_write_tokens_per_hour,
            region,
        )
        return list(cached)

    def _price_bedrock_uncached(
        self,
        provider: str,
        model: str,
        tier: str,
        input_tokens_per_hour: int,
        output_tokens_per_hour: int,
        cache_read_tokens_per_hour: int,
        cache_write_tokens_per_hour: int,
        region: str,
    ) -> list[LineItem]:
        """Uncached implementation of price_bedrock."""
        items: list[LineItem] = []
        product_attrs = {
            "region": region,
            "provider": provider,
            "model": model,
            "tier": tier,
        }
        base_props = {"ModelDeveloper": provider, "ModelId": model}
        identity = model_identity(model)
        if identity is not None:
            base_props["ModelFamily"] = identity.family
            if identity.version is not None:
                base_props["ModelVersion"] = identity.version

        # Cache prices decide whether the ordinary input meter can say
        # "Uncached": only when the price book separates both cache reads and
        # cache writes from input does that meter cover input tokens that never
        # touched the cache.
        cache_read_found, cache_read_reason, cache_read_rate = self._traverse(
            "bedrock", region, "models", provider, model, tier, "cache_read_per_million"
        )
        cache_write_found, cache_write_reason, cache_write_rate = self._traverse(
            "bedrock", region, "models", provider, model, tier, "cache_write_per_million"
        )
        has_both_cache_prices = (
            cache_read_found
            and cache_read_rate is not None
            and cache_write_found
            and cache_write_rate is not None
        )

        # Look up input token rate & usage type
        found_in, _, in_rate = self._traverse(
            "bedrock", region, "models", provider, model, tier, "input_per_million"
        )
        _, _, in_usage = self._traverse(
            "bedrock", region, "models", provider, model, tier, "input_usagetype"
        )
        if not found_in or in_rate is None:
            self._record_fallback(
                "bedrock",
                region,
                f"models.{provider}.{model}.{tier}.input_per_million",
                DEFAULT_BEDROCK_INPUT_PRICE,
            )
            in_rate_val = DEFAULT_BEDROCK_INPUT_PRICE
            in_usage_val = f"USE1-{model.replace(' ', '')}-input-tokens"
        else:
            in_rate_val = float(in_rate)
            in_usage_val = str(in_usage)

        if input_tokens_per_hour > 0:
            input_props = {**base_props, "TokenDirection": "Input"}
            if has_both_cache_prices:
                input_props["TokenCacheAction"] = "Uncached"
            items.append(
                LineItem(
                    usage_type=in_usage_val,
                    operation="InvokeModel",
                    unit="Tokens",
                    quantity=Decimal(input_tokens_per_hour),
                    rate=Decimal(str(in_rate_val)) / Decimal("1000000"),
                    product_attributes=product_attrs,
                    meter="Input Tokens",
                    pricing_block=_BEDROCK_PRICING_BLOCK,
                    focus_properties=input_props,
                )
            )

        # Look up output token rate & usage type
        found_out, _, out_rate = self._traverse(
            "bedrock", region, "models", provider, model, tier, "output_per_million"
        )
        _, _, out_usage = self._traverse(
            "bedrock", region, "models", provider, model, tier, "output_usagetype"
        )
        if not found_out or out_rate is None:
            self._record_fallback(
                "bedrock",
                region,
                f"models.{provider}.{model}.{tier}.output_per_million",
                DEFAULT_BEDROCK_OUTPUT_PRICE,
            )
            out_rate_val = DEFAULT_BEDROCK_OUTPUT_PRICE
            out_usage_val = f"USE1-{model.replace(' ', '')}-output-tokens"
        else:
            out_rate_val = float(out_rate)
            out_usage_val = str(out_usage)

        if output_tokens_per_hour > 0:
            items.append(
                LineItem(
                    usage_type=out_usage_val,
                    operation="InvokeModel",
                    unit="Tokens",
                    quantity=Decimal(output_tokens_per_hour),
                    rate=Decimal(str(out_rate_val)) / Decimal("1000000"),
                    product_attributes=product_attrs,
                    meter="Output Tokens",
                    pricing_block=_BEDROCK_PRICING_BLOCK,
                    focus_properties={**base_props, "TokenDirection": "Output"},
                )
            )

        # Optional cache read tokens
        if cache_read_tokens_per_hour > 0:
            _, _, cr_usage = self._traverse(
                "bedrock", region, "models", provider, model, tier, "cache_read_usagetype"
            )
            if cache_read_found and cache_read_rate is not None and cr_usage is not None:
                items.append(
                    LineItem(
                        usage_type=str(cr_usage),
                        operation="InvokeModel",
                        unit="Tokens",
                        quantity=Decimal(cache_read_tokens_per_hour),
                        rate=Decimal(str(cache_read_rate)) / Decimal("1000000"),
                        product_attributes=product_attrs,
                        meter="Cache Read Input Tokens",
                        pricing_block=_BEDROCK_PRICING_BLOCK,
                        focus_properties={
                            **base_props,
                            "TokenDirection": "Input",
                            "TokenCacheAction": "Read",
                        },
                    )
                )
            else:
                reason = (
                    f"cache read tokens are not billed: {cache_read_reason or 'cache_read_per_million absent'}"
                    if not cache_read_found or cache_read_rate is None
                    else "cache read tokens are not billed: cache_read_usagetype absent"
                )
                self._record_fallback(
                    "bedrock",
                    region,
                    f"models.{provider}.{model}.{tier}.cache_read_per_million",
                    0.0,
                    reason=reason,
                )

        # Optional cache write tokens
        if cache_write_tokens_per_hour > 0:
            _, _, cw_usage = self._traverse(
                "bedrock", region, "models", provider, model, tier, "cache_write_usagetype"
            )
            if cache_write_found and cache_write_rate is not None and cw_usage is not None:
                items.append(
                    LineItem(
                        usage_type=str(cw_usage),
                        operation="InvokeModel",
                        unit="Tokens",
                        quantity=Decimal(cache_write_tokens_per_hour),
                        rate=Decimal(str(cache_write_rate)) / Decimal("1000000"),
                        product_attributes=product_attrs,
                        meter="Cache Write Input Tokens",
                        pricing_block=_BEDROCK_PRICING_BLOCK,
                        focus_properties={
                            **base_props,
                            "TokenDirection": "Input",
                            "TokenCacheAction": "Write",
                        },
                    )
                )
            else:
                reason = (
                    f"cache write tokens are not billed: {cache_write_reason or 'cache_write_per_million absent'}"
                    if not cache_write_found or cache_write_rate is None
                    else "cache write tokens are not billed: cache_write_usagetype absent"
                )
                self._record_fallback(
                    "bedrock",
                    region,
                    f"models.{provider}.{model}.{tier}.cache_write_per_million",
                    0.0,
                    reason=reason,
                )

        return items

    def get_bedrock_hourly_price(
        self,
        provider: str,
        model: str,
        tier: str = "standard",
        input_tokens_per_hour: int = 0,
        output_tokens_per_hour: int = 0,
        cache_read_tokens_per_hour: int = 0,
        cache_write_tokens_per_hour: int = 0,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for Amazon Bedrock foundation model inference."""
        return _sum_line_items(
            self.price_bedrock(
                provider=provider,
                model=model,
                tier=tier,
                input_tokens_per_hour=input_tokens_per_hour,
                output_tokens_per_hour=output_tokens_per_hour,
                cache_read_tokens_per_hour=cache_read_tokens_per_hour,
                cache_write_tokens_per_hour=cache_write_tokens_per_hour,
                region=region,
            )
        )

    def price_sagemaker(
        self,
        instance_type: str,
        use: str,
        instance_count: int = 1,
        region: str = "us-east-1",
    ) -> list[LineItem]:
        """Get structured line items for SageMaker instance hours.

        Memoized per PricingLoader instance; every call returns a
        defensive copy of the cached list.

        Args:
            instance_type: ML instance type (e.g. "ml.m5.xlarge").
            use: What the hours are for: "inference", "notebook", "training",
                "processing" or "transform".
            instance_count: Number of instances running.
            region: The AWS region.
        """
        return list(self._price_sagemaker_cache(instance_type, use, instance_count, region))

    def _price_sagemaker_uncached(
        self, instance_type: str, use: str, instance_count: int, region: str
    ) -> list[LineItem]:
        """Get structured line items for SageMaker instance hours."""
        return [
            LineItem(
                usage_type=sagemaker_instance(use, instance_type, region),
                operation="RunInstance",
                unit="Hrs",
                quantity=Decimal(instance_count),
                rate=self._sagemaker_rate(instance_type, use, region),
                product_attributes={
                    "instanceType": sagemaker_instance_attribute(use, instance_type),
                    "region": region,
                },
                meter="Compute Usage",
            )
        ]

    def _sagemaker_rate(self, instance_type: str, use: str, region: str) -> Decimal:
        """Return the hourly rate of one instance for ``use``.

        A type whose rate depends on the use has one key per use AWS sells;
        ``hourly_price`` is there only when one rate covers them all. A use with
        neither key is not sold, or not bundled, and is never priced at another
        use's rate.
        """
        use_key = f"{use}_hourly_price"
        found, reason, value = self._traverse("sagemaker", region, instance_type, use_key)
        if not found:
            shared, _, shared_value = self._traverse(
                "sagemaker", region, instance_type, "hourly_price"
            )
            if shared:
                found, value = True, shared_value
        if found and _is_price(value):
            return _decimal_rate(value)
        self._record_fallback(
            "sagemaker",
            region,
            f"{instance_type}.{use_key}",
            DEFAULT_HOURLY_PRICE,
            reason=f"invalid value: {value!r}" if found else reason,
        )
        return Decimal(str(DEFAULT_HOURLY_PRICE))

    def get_sagemaker_hourly_price(
        self,
        instance_type: str,
        use: str,
        instance_count: int = 1,
        region: str = "us-east-1",
    ) -> float:
        """Get the hourly price for SageMaker instances."""
        return _sum_line_items(
            self.price_sagemaker(
                instance_type=instance_type,
                use=use,
                instance_count=instance_count,
                region=region,
            )
        )
