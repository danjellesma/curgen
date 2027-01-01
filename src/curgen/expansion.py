"""Polars vectorized expansion of billing intervals into hourly CUR rows.

This module implements:
1. `UsageGeneratorSpec` (alias `GeneratorSpec`): Specification for parameterized
   usage curves over time (constant, linear growth, step, seasonal, seeded random)
   for dynamic resources like S3 storage growth, Lambda invocations, and data transfer.
2. `expand_intervals_to_hours`: Vectorized expansion of closed `BillingInterval`s
   into hourly rows via Polars expressions, with hoisted ISO timestamp formatting,
   vectorized pricing and cost evaluation, and explicit deterministic sorting.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

import polars as pl

from curgen import s3_storage
from curgen.billing_interval import BillingInterval, rds_instance_hours_billable
from curgen.focus_metadata import focus_service_info
from curgen.models import AURORA_IO_OPTIMIZED, AuroraClusterState, RDSState
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.usage_tiers import apply_tier_mixes
from curgen.usage_types import (
    EBS_SNAPSHOT_CHARGES,
    RDS_INSTANCE_USAGE_PREFIXES,
    UNUSED_RESERVATION_USAGE,
    always_short,
    inter_region_transfer,
    opensearch_node_type,
    rds_instance,
    regional,
    sagemaker_instance,
    sagemaker_instance_attribute,
)
from curgen.zones import resolve_availability_zone

#: Resource types billed under AmazonCloudWatch beside log groups.
_CLOUDWATCH_MONITORING_TYPES = frozenset(
    {"cloudwatch_alarm", "cloudwatch_dashboard", "cloudwatch_metrics"}
)


def _ec2_interval_purchase_fields(
    interval: BillingInterval, key: tuple[Any, ...]
) -> tuple[str, str | None, str | None]:
    """Read an EC2 interval's purchase option, Spot multiplier and resolved zone.

    On-demand keys stay six slots; Spot keys append ``"spot"`` and the day's
    multiplier. Every renderer resolves the zone through the shared resolver so
    the Spot operation suffix matches.

    Args:
        interval: The billing interval.
        key: ``interval.key``.

    Returns:
        ``(purchase_option, spot_price_multiplier, availability_zone)``; the last two are
        ``None`` for on-demand.
    """
    purchase_option = "spot" if len(key) > 6 and str(key[6]) == "spot" else "on_demand"
    if purchase_option == "on_demand":
        return purchase_option, None, None
    multiplier = str(key[7]) if len(key) > 7 else None
    zone = resolve_availability_zone(
        interval.resource_id, interval.region, interval.availability_zone
    )
    return purchase_option, multiplier, zone


# CUR column headers following AWS CUR specification (legacy 1.0 schema)
CUR_COLUMNS: list[str] = [
    "lineItem/UsageStartDate",
    "lineItem/UsageEndDate",
    "lineItem/ResourceId",
    "lineItem/UsageAccountId",
    "lineItem/ProductCode",
    "lineItem/UsageType",
    "lineItem/UnblendedCost",
    "lineItem/UnblendedRate",
    "product/instanceType",
    "product/region",
    "product/loadBalancerType",
    "product/volumeType",
    "product/memorySize",
    "product/billingMode",
]


@dataclass(frozen=True)
class UsageGeneratorSpec:
    """Specification for parameterized usage curves over time.

    Used for resources with varying usage (e.g. S3 storage growth, Lambda
    invocations, data transfer) evaluated vectorially over expanded intervals.

    Attributes:
        pattern: Curve shape ("constant", "linear", "linear_growth", "step",
            "seasonal", "random", "seeded_random").
        base_value: Initial or base quantity at hour 0.
        growth_rate: Rate of change per hour.
        amplitude: Peak amplitude for periodic / sinusoidal variations.
        period_hours: Period in hours for seasonal variations.
        step_hour: Hour threshold where step change occurs.
        seed: Seed for deterministic pseudo-random noise.
        noise_scale: Magnitude of random fluctuations.
        min_value: Optional lower bound for usage values.
        max_value: Optional upper bound for usage values.
        target_attribute: Attribute or metric this spec governs
            (e.g. "storage_bytes", "storage_gb", "invocations", "requests", "usage").
        unit_rate: Optional explicit price per unit. If None, derived from pricing loader.
    """

    pattern: str = "constant"
    base_value: float = 0.0
    growth_rate: float = 0.0
    amplitude: float = 0.0
    period_hours: float = 24.0
    step_hour: float = 12.0
    seed: int | None = None
    noise_scale: float = 0.0
    min_value: float | None = None
    max_value: float | None = None
    target_attribute: str = "usage"
    unit_rate: float | None = None

    def evaluate_expr(self, hour_col: str = "hour_offset") -> pl.Expr:
        """Construct a vectorized Polars expression for this curve over an hour column."""
        h = pl.col(hour_col)
        pat = self.pattern.lower()

        if pat in ("constant", "flat"):
            expr = pl.lit(float(self.base_value))
        elif pat in ("linear", "linear_growth", "growth"):
            expr = pl.lit(float(self.base_value)) + pl.lit(float(self.growth_rate)) * h.cast(
                pl.Float64
            )
        elif pat in ("step",):
            expr = (
                pl.when(h.cast(pl.Float64) >= float(self.step_hour))
                .then(pl.lit(float(self.base_value + self.growth_rate)))
                .otherwise(pl.lit(float(self.base_value)))
            )
        elif pat in ("seasonal", "sinusoidal", "diurnal", "periodic"):
            omega = 2.0 * math.pi / float(self.period_hours)
            expr = (
                pl.lit(float(self.base_value))
                + pl.lit(float(self.amplitude)) * (h.cast(pl.Float64) * omega).sin()
            )
        elif pat in ("random", "seeded_random"):
            seed_val = self.seed if self.seed is not None else 42
            # Deterministic 64-bit hash mapped to uniform [-1.0, 1.0]
            uniform = h.hash(seed=seed_val).cast(pl.Float64) / 18446744073709551615.0
            noise = (uniform * 2.0 - 1.0) * float(self.noise_scale)
            expr = (
                pl.lit(float(self.base_value))
                + pl.lit(float(self.growth_rate)) * h.cast(pl.Float64)
                + noise
            )
        else:
            expr = pl.lit(float(self.base_value)) + pl.lit(float(self.growth_rate)) * h.cast(
                pl.Float64
            )

        if self.min_value is not None:
            expr = (
                pl.when(expr < float(self.min_value))
                .then(pl.lit(float(self.min_value)))
                .otherwise(expr)
            )
        if self.max_value is not None:
            expr = (
                pl.when(expr > float(self.max_value))
                .then(pl.lit(float(self.max_value)))
                .otherwise(expr)
            )

        return expr

    def evaluate(
        self, hours: int | float | Sequence[int | float] | pl.Series
    ) -> list[float] | float:
        """Evaluate the generator spec for given hour offset(s)."""
        if isinstance(hours, (int, float)):
            df = pl.DataFrame({"hour_offset": [int(hours)]})
            res = df.select(self.evaluate_expr("hour_offset").alias("val"))["val"].to_list()
            return float(res[0])
        elif isinstance(hours, pl.Series):
            df = pl.DataFrame({"hour_offset": hours})
            res_series: list[float] = df.select(self.evaluate_expr("hour_offset").alias("val"))[
                "val"
            ].to_list()
            return res_series
        else:
            df = pl.DataFrame({"hour_offset": list(hours)})
            res_list: list[float] = df.select(self.evaluate_expr("hour_offset").alias("val"))[
                "val"
            ].to_list()
            return res_list


# Alias for compatibility
GeneratorSpec = UsageGeneratorSpec


def _is_rds_instance_hour_item(item: LineItem) -> bool:
    """Return whether a line item is an RDS DB-instance-hour usage row."""
    return any(prefix in item.usage_type for prefix in RDS_INSTANCE_USAGE_PREFIXES)


def is_extended_support_item(item: LineItem) -> bool:
    """Return whether a line item is an RDS or EKS Extended Support surcharge row."""
    return "extendedsupport:" in item.usage_type.lower() or item.operation == "ExtendedSupport"


def filter_rds_items_for_state(
    items: Sequence[LineItem],
    rds_state: RDSState | str,
) -> list[LineItem]:
    """Drop RDS instance-hour and Extended Support items when instance hours are not billed.

    A stopped, stopping or starting RDS instance keeps billing provisioned
    storage, provisioned IOPS and any backup storage; only instance hours and
    the per-vCPU-hour Extended Support surcharge follow ``AVAILABLE``. Every
    renderer prices through this helper (directly or via
    :func:`get_interval_line_items`) so CUR 2.0, FOCUS, ground truth and
    commitment allocation agree.

    Args:
        items: Priced RDS line items from ``PricingLoader.price_rds``.
        rds_state: The interval's or resource's RDS state.

    Returns:
        ``items`` unchanged while instance hours bill, otherwise without the
        instance-hour and Extended Support items.
    """
    if rds_instance_hours_billable(rds_state):
        return list(items)
    return [
        item
        for item in items
        if not _is_rds_instance_hour_item(item) and not is_extended_support_item(item)
    ]


@dataclass(frozen=True)
class _IntervalCURMetadata:
    """Resolved CUR attributes and base pricing for a billing interval."""

    product_code: str
    usage_type: str
    base_rate: float
    base_cost: float
    instance_type: str
    region: str
    lb_type: str
    volume_type: str
    memory_size: str
    billing_mode: str
    unit_rate_for_varying: float | None = None
    target_attribute: str = "usage"


def _aurora_line_items(interval: BillingInterval, loader: PricingLoader) -> list[LineItem]:
    """Price an Aurora cluster or instance from its billing key."""
    key = interval.key
    if interval.resource_type == "aurora_instance":
        return loader.price_aurora_instance(
            engine=key[4],
            db_instance_class=key[5],
            io_optimized=key[6] == AURORA_IO_OPTIMIZED,
            average_acu=key[7],
            region=interval.region,
        )
    return loader.price_aurora_cluster(
        engine=key[4],
        io_optimized=key[5] == AURORA_IO_OPTIMIZED,
        storage_gb=key[6],
        monthly_io_requests=key[7],
        backup_storage_gb=key[8],
        region=interval.region,
        serving=key[1] is AuroraClusterState.AVAILABLE,
    )


def _no_price(*_args: Any, **_kwargs: Any) -> float:
    """Stand-in pricing method returning zero when only descriptive metadata is needed."""
    return 0.0


def _no_line_items(*_args: Any, **_kwargs: Any) -> list[LineItem]:
    """Stand-in ``price_*`` method returning no line items."""
    return []


class _NoPricingLoader:
    """Pricing loader stand-in for callers that only need CUR descriptive metadata.

    ``get_interval_cur_metadata`` resolves descriptive fields (product code, instance type,
    volume type, ...) from the interval key alone, and separately prices the interval for its
    callers that read ``base_rate``/``base_cost``. Renderers that only read the descriptors used
    to pay for the pricing lookup on every interval even though they priced the same interval
    again through :func:`get_interval_line_items`. Passing ``include_pricing=False`` swaps this
    stand-in in so every ``get_*`` returns 0.0 and every ``price_*`` returns ``[]``.
    """

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        return _no_line_items if name.startswith("price_") else _no_price


_NO_PRICING_LOADER: PricingLoader = cast(PricingLoader, _NoPricingLoader())


def get_interval_cur_metadata(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
    *,
    include_pricing: bool = True,
) -> _IntervalCURMetadata:
    """Extract the 12 fixed CUR attributes and base pricing for an interval.

    Matches the mapping originally implemented by the retired CUR 1.0
    `CURObserver._write_*_cur_row`.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        include_pricing: Whether to resolve ``base_rate``/``base_cost`` (and the varying
            rate helpers). Callers that only read descriptive metadata pass ``False`` and
            avoid a pricing lookup they would repeat through
            :func:`get_interval_line_items`.

    Returns:
        The interval's descriptive metadata, with pricing fields zeroed when
        ``include_pricing`` is false.
    """
    if not include_pricing:
        pricing_loader = _NO_PRICING_LOADER
    key = interval.key
    svc = interval.resource_type.lower().replace("-", "_")

    if svc == "ec2":
        instance_type = str(key[3]) if len(key) > 3 else "m5.large"
        # EC2 billing keys carry the platform at slots 4 and 5 (WP-16); every
        # other service's key is shorter, so it keeps the shared defaults.
        operating_system = str(key[4]) if len(key) > 4 else "Linux"
        tenancy = str(key[5]) if len(key) > 5 else "Shared"
        purchase_option, spot_multiplier, zone = _ec2_interval_purchase_fields(interval, key)
        if purchase_option == "spot":
            items = pricing_loader.price_ec2(
                service="ec2",
                region=interval.region,
                instance_type=instance_type,
                operating_system=operating_system,
                tenancy=tenancy,
                purchase_option="spot",
                spot_price_multiplier=spot_multiplier,
                availability_zone=zone,
            )
            rate = float(sum((item.cost for item in items), Decimal("0")))
            usage_type = f"SpotUsage:{instance_type}"
        else:
            rate = pricing_loader.get_hourly_price(
                service="ec2",
                region=interval.region,
                instance_type=instance_type,
                operating_system=operating_system,
                tenancy=tenancy,
            )
            usage_type = f"BoxUsage:{instance_type}"
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=rate,
            instance_type=instance_type,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "capacity_reservation":
        instance_type = str(key[3])
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type=f"{UNUSED_RESERVATION_USAGE}{instance_type}",
            # Priced per line item: the rate alone cannot say how much is unused.
            base_rate=0.0,
            base_cost=0.0,
            instance_type=instance_type,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "elb":
        lb_type = str(key[3]) if len(key) > 3 else "application"
        lcu_hours = float(key[4]) if len(key) > 4 else 0.0
        rate = pricing_loader.get_elb_hourly_price(
            lb_type=lb_type,
            lcu_hours=lcu_hours,
            region=interval.region,
        )
        usage_type_map = {
            "application": "LoadBalancerUsage",
            "network": "LoadBalancerUsage",
            "gateway": "LoadBalancerUsage",
        }
        usage_type = usage_type_map.get(lb_type, "LoadBalancerUsage")
        return _IntervalCURMetadata(
            product_code="AWSELB",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type=lb_type,
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "ebs_snapshot":
        items = _priced_interval_line_items(interval, pricing_loader)
        cost = float(sum(item.quantity * item.rate for item in items))
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type=EBS_SNAPSHOT_CHARGES[str(key[1].value)][0],
            base_rate=cost,
            base_cost=cost,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "ebs":
        volume_type = str(key[3]) if len(key) > 3 else "gp3"
        size_gb = int(key[4]) if len(key) > 4 else 20
        iops = int(key[5]) if len(key) > 5 and key[5] is not None else 3000
        throughput = int(key[6]) if len(key) > 6 and key[6] is not None else 125
        rate = pricing_loader.get_ebs_hourly_price(
            volume_type=volume_type,
            size_gb=size_gb,
            iops=iops,
            throughput=throughput,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type=f"EBS:VolumeUsage.{volume_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type=volume_type,
            memory_size="",
            billing_mode="",
        )

    if svc == "lambda":
        memory_mb = int(key[4]) if len(key) > 4 else 128
        invocations_per_hour = int(key[5]) if len(key) > 5 else 1000
        avg_duration_ms = int(key[6]) if len(key) > 6 else 100
        rate = pricing_loader.get_lambda_hourly_price(
            memory_mb=memory_mb,
            region=interval.region,
            estimated_invocations_per_hour=invocations_per_hour,
            avg_duration_ms=avg_duration_ms,
        )
        unit_rate = pricing_loader.get_lambda_hourly_price(
            memory_mb=memory_mb,
            region=interval.region,
            estimated_invocations_per_hour=1,
            avg_duration_ms=avg_duration_ms,
        )
        return _IntervalCURMetadata(
            product_code="AWSLambda",
            usage_type="Lambda-GB-Second",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size=str(memory_mb),
            billing_mode="",
            unit_rate_for_varying=unit_rate,
            target_attribute="invocations",
        )

    if svc == "dynamodb":
        billing_mode = str(key[3]) if len(key) > 3 else "PROVISIONED"
        rcu = int(key[4]) if len(key) > 4 else 5
        wcu = int(key[5]) if len(key) > 5 else 5
        storage_gb = float(key[6]) if len(key) > 6 else 1.0
        table_class = str(key[7]) if len(key) > 7 else "STANDARD"
        rate = pricing_loader.get_dynamodb_hourly_price(
            billing_mode=billing_mode,
            read_capacity_units=rcu,
            write_capacity_units=wcu,
            storage_gb=storage_gb,
            region=interval.region,
            table_class=table_class,
        )
        usage_type = "ReadCapacityUnit-Hrs" if billing_mode == "PROVISIONED" else "ReadRequestUnits"
        if table_class == "STANDARD_IA":
            usage_type = f"IA-{usage_type}"
        return _IntervalCURMetadata(
            product_code="AmazonDynamoDB",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=billing_mode,
        )

    if svc in ("eks_cluster", "eks"):
        extended = bool(key[4]) if len(key) > 4 else False
        rate = pricing_loader.get_eks_cluster_hourly_price(
            region=interval.region, extended_support=extended
        )
        return _IntervalCURMetadata(
            product_code="AmazonEKS",
            usage_type=always_short("AmazonEKS-Hours:perCluster", interval.region),
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc in ("eks_nodegroup", "nodegroup"):
        instance_types = (
            list(key[4]) if len(key) > 4 and isinstance(key[4], (list, tuple)) else ["t3.medium"]
        )
        desired_size = int(key[5]) if len(key) > 5 else 2
        primary_type = instance_types[0] if instance_types else "t3.medium"
        rate = pricing_loader.get_eks_nodegroup_hourly_price(
            instance_types=instance_types,
            desired_size=desired_size,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            # Node-group instances are billed as EC2, not EKS.
            product_code="AmazonEC2",
            usage_type=f"BoxUsage:{primary_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type=primary_type,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "ecs_service":
        launch_type = str(key[4]) if len(key) > 4 else "FARGATE"
        running_count = int(key[5]) if len(key) > 5 else 1
        cpu = str(key[6]) if len(key) > 6 else "256"
        memory = str(key[7]) if len(key) > 7 else "512"
        rate = pricing_loader.get_ecs_service_hourly_price(
            cpu=cpu,
            memory=memory,
            desired_count=running_count,
            launch_type=launch_type,
            region=interval.region,
        )
        usage_type = (
            always_short("Fargate-vCPU-Hours:perCPU", interval.region)
            if launch_type in ("FARGATE", "FARGATE_SPOT")
            else "EC2-Hours:perTask"
        )
        return _IntervalCURMetadata(
            product_code="AmazonECS",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size=memory,
            billing_mode=launch_type,
        )

    if svc == "ecs_task":
        launch_type = str(key[4]) if len(key) > 4 else "FARGATE"
        cpu_val = str(key[5]) if len(key) > 5 else "256"
        memory_val = str(key[6]) if len(key) > 6 else "512"
        rate = pricing_loader.get_ecs_fargate_hourly_price(
            cpu=cpu_val,
            memory=memory_val,
            region=interval.region,
            spot=(launch_type == "FARGATE_SPOT"),
        )
        return _IntervalCURMetadata(
            product_code="AmazonECS",
            usage_type=always_short("Fargate-vCPU-Hours:perCPU", interval.region),
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size=str(memory_val),
            billing_mode=launch_type,
        )

    if svc == "elasticache":
        engine = str(key[4]) if len(key) > 4 else "redis"
        node_type = str(key[5]) if len(key) > 5 else "cache.t3.micro"
        num_cache_nodes = int(key[6]) if len(key) > 6 else 1
        rate = pricing_loader.get_elasticache_hourly_price(
            node_type=node_type,
            engine=engine,
            num_nodes=num_cache_nodes,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonElastiCache",
            usage_type=f"NodeUsage:{node_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type=node_type,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=engine,
        )

    if svc == "redshift":
        node_type = str(key[4]) if len(key) > 4 else "dc2.large"
        number_of_nodes = int(key[5]) if len(key) > 5 else 1
        rate = pricing_loader.get_redshift_hourly_price(
            node_type=node_type,
            number_of_nodes=number_of_nodes,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonRedshift",
            usage_type=f"NodeUsage:{node_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type=node_type,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "opensearch":
        instance_type = str(key[4]) if len(key) > 4 else "m5.large.search"
        instance_count = int(key[5]) if len(key) > 5 else 1
        ebs_volume_size = int(key[6]) if len(key) > 6 else 20
        ebs_volume_type = str(key[7]) if len(key) > 7 else "gp3"
        dedicated_master_enabled = bool(key[8]) if len(key) > 8 else False
        dedicated_master_type = str(key[9]) if len(key) > 9 and key[9] is not None else None
        dedicated_master_count = int(key[10]) if len(key) > 10 else 0
        rate = pricing_loader.get_opensearch_hourly_price(
            instance_type=instance_type,
            instance_count=instance_count,
            ebs_volume_size=ebs_volume_size,
            region=interval.region,
            ebs_volume_type=ebs_volume_type,
            dedicated_master_enabled=dedicated_master_enabled,
            dedicated_master_type=dedicated_master_type,
            dedicated_master_count=dedicated_master_count,
        )
        return _IntervalCURMetadata(
            product_code="AmazonES",
            usage_type=f"ESInstance:{opensearch_node_type(instance_type)}",
            base_rate=rate,
            base_cost=rate,
            instance_type=instance_type,
            region=interval.region,
            lb_type="",
            volume_type=ebs_volume_type,
            memory_size="",
            billing_mode="",
        )

    if svc == "rds":
        engine = str(key[4]) if len(key) > 4 else "mysql"
        db_instance_class = str(key[5]) if len(key) > 5 else "db.t3.medium"
        allocated_storage = int(key[6]) if len(key) > 6 else 20
        storage_type = str(key[7]) if len(key) > 7 else "gp2"
        iops_val = int(key[8]) if len(key) > 8 and key[8] is not None else 0
        multi_az = bool(key[9]) if len(key) > 9 else False
        engine_version = str(key[10]) if len(key) > 10 else "8.0"
        extended = bool(key[11]) if len(key) > 11 else False
        tier = str(key[12]) if len(key) > 12 else "yr1_yr2"
        rds_state = key[1] if len(key) > 1 else RDSState.AVAILABLE
        rate = float(
            sum(
                (
                    item.cost
                    for item in filter_rds_items_for_state(
                        pricing_loader.price_rds(
                            engine=engine,
                            db_instance_class=db_instance_class,
                            allocated_storage=allocated_storage,
                            storage_type=storage_type,
                            iops=iops_val,
                            multi_az=multi_az,
                            region=interval.region,
                            extended_support=extended,
                            extended_support_tier=tier,
                            engine_version=engine_version,
                        ),
                        rds_state,
                    )
                ),
                Decimal("0"),
            )
        )
        return _IntervalCURMetadata(
            product_code="AmazonRDS",
            usage_type=rds_instance(db_instance_class, multi_az=multi_az),
            base_rate=rate,
            base_cost=rate,
            instance_type=db_instance_class,
            region=interval.region,
            lb_type="",
            volume_type=storage_type,
            memory_size="",
            billing_mode=engine,
        )

    if svc == "sqs":
        fifo_queue = bool(key[4]) if len(key) > 4 else False
        monthly_requests = int(key[5]) if len(key) > 5 else 0
        queue_type = "FIFO" if fifo_queue else "Standard"
        rate = pricing_loader.get_sqs_hourly_price(
            fifo_queue=fifo_queue,
            monthly_requests=monthly_requests,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AWSQueueService",
            usage_type=f"Requests-{queue_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=queue_type,
        )

    if svc == "sns":
        fifo_topic = bool(key[4]) if len(key) > 4 else False
        monthly_notifications = int(key[5]) if len(key) > 5 else 0
        topic_type = "FIFO" if fifo_topic else "Standard"
        rate = pricing_loader.get_sns_hourly_price(
            monthly_notifications=monthly_notifications,
            region=interval.region,
            fifo_topic=fifo_topic,
        )
        return _IntervalCURMetadata(
            product_code="AmazonSNS",
            usage_type=f"Publish-{topic_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=topic_type,
        )

    if svc == "s3":
        storage_class = s3_storage.usage_from_key(key).storage_class
        rate = sum_line_items(_priced_interval_line_items(interval, pricing_loader))
        unit_rate_gb = pricing_loader.get_s3_hourly_price(
            storage_class=storage_class,
            storage_gb=1.0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonS3",
            usage_type=f"TimedStorage-{storage_class}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type=storage_class,
            memory_size="",
            billing_mode="",
            unit_rate_for_varying=unit_rate_gb,
            target_attribute="storage_bytes",
        )

    if svc in ("natgateway", "nat_gateway"):
        data_processed_gb = float(key[4]) if len(key) > 4 else 0.0
        rate = pricing_loader.get_natgateway_hourly_price(
            data_processed_gb=data_processed_gb,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type="NatGateway-Hours",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="public",
        )

    if svc in ("public_ipv4", "vpc_endpoint", "transit_gateway_attachment"):
        if svc == "public_ipv4":
            usage_type = "PublicIPv4:IdleAddress" if key[4] == "idle" else "PublicIPv4:InUseAddress"
            rate = pricing_loader.get_public_ipv4_hourly_price(
                address_status=str(key[4]), region=interval.region
            )
        elif svc == "vpc_endpoint":
            usage_type = "VpcEndpoint-Hours"
            rate = pricing_loader.get_vpc_endpoint_hourly_price(
                availability_zone_count=int(key[4]),
                gb_per_hour=float(key[5]),
                region=interval.region,
            )
        else:
            usage_type = "TransitGateway-Hours"
            rate = pricing_loader.get_transit_gateway_attachment_hourly_price(
                gb_per_hour=float(key[4]), region=interval.region
            )
        return _IntervalCURMetadata(
            product_code="AmazonVPC",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc in _CLOUDWATCH_MONITORING_TYPES:
        items = _priced_interval_line_items(interval, pricing_loader)
        rate = sum_line_items(items)
        return _IntervalCURMetadata(
            product_code="AmazonCloudWatch",
            usage_type=items[0].usage_type if items else "",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc in ("cloudwatchlogs", "cloudwatch_logs", "logs"):
        stored_bytes = int(key[4]) if len(key) > 4 else 0
        ingested_bytes = int(key[5]) if len(key) > 5 else 0
        stored_gb = stored_bytes / (1024.0**3)
        ingested_gb = ingested_bytes / (1024.0**3)
        rate = pricing_loader.get_cloudwatchlogs_hourly_price(
            stored_gb=stored_gb,
            ingested_gb_per_month=ingested_gb,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonCloudWatch",
            usage_type="DataProcessing-Bytes",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "cloudfront":
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        dt_gb = float(key[6]) if len(key) > 6 else 0.0
        price_class = "PriceClass_100"
        rate = pricing_loader.get_cloudfront_hourly_price(
            monthly_requests=monthly_reqs,
            data_transfer_gb=dt_gb,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonCloudFront",
            usage_type=f"Requests-{price_class}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=price_class,
        )

    if svc in ("secretsmanager", "secrets_manager"):
        monthly_api_calls = int(key[4]) if len(key) > 4 else 0
        rate = pricing_loader.get_secretsmanager_hourly_price(
            monthly_api_calls=monthly_api_calls,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AWSSecretsManager",
            usage_type="SecretsManagerSecret",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "kms":
        key_spec = str(key[4]) if len(key) > 4 else "SYMMETRIC_DEFAULT"
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        key_manager = str(key[6]) if len(key) > 6 else "CUSTOMER"
        rate = pricing_loader.get_kms_hourly_price(
            key_spec=key_spec,
            monthly_requests=monthly_reqs,
            key_manager=key_manager,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="awskms",
            usage_type="KMS-Requests",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc in ("apigateway", "api_gateway"):
        api_type = str(key[4]) if len(key) > 4 else "REST"
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        rate = pricing_loader.get_apigateway_hourly_price(
            api_type=api_type,
            monthly_requests=monthly_reqs,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonApiGateway",
            usage_type=f"ApiGateway-{api_type}",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "bedrock":
        provider = str(key[4]) if len(key) > 4 else "Amazon"
        model_id = str(key[5]) if len(key) > 5 else "Nova 2.0 Lite"
        tier = str(key[6]) if len(key) > 6 else "standard"
        hourly_in = int(key[7]) if len(key) > 7 else 0
        hourly_out = int(key[8]) if len(key) > 8 else 0
        hourly_cr = int(key[9]) if len(key) > 9 else 0
        hourly_cw = int(key[10]) if len(key) > 10 else 0
        rate = pricing_loader.get_bedrock_hourly_price(
            provider=provider,
            model=model_id,
            tier=tier,
            input_tokens_per_hour=hourly_in,
            output_tokens_per_hour=hourly_out,
            cache_read_tokens_per_hour=hourly_cr,
            cache_write_tokens_per_hour=hourly_cw,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonBedrock",
            usage_type="InvokeModel",
            base_rate=rate,
            base_cost=rate,
            instance_type=model_id,
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode=tier,
        )

    if svc == "sagemaker_endpoint" or svc == "sagemaker_notebook" or svc == "sagemaker_job":
        use = str(key[4])
        instance_type = str(key[5])
        rate = pricing_loader.get_sagemaker_hourly_price(
            instance_type=instance_type,
            use=use,
            instance_count=int(key[6]),
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonSageMaker",
            usage_type=sagemaker_instance(use, instance_type, interval.region),
            base_rate=rate,
            base_cost=rate,
            instance_type=sagemaker_instance_attribute(use, instance_type),
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "athena_workgroup":
        rate = pricing_loader.get_athena_workgroup_hourly_price(
            monthly_tb_scanned=float(key[4]) if len(key) > 4 else 0.0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonAthena",
            usage_type="DataScannedInTB",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "athena_capacity_reservation":
        rate = pricing_loader.get_athena_capacity_reservation_hourly_price(
            dpus=int(key[4]) if len(key) > 4 else 0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AmazonAthena",
            usage_type="ReservedCapacityInDPUHours",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "glue_job":
        rate = pricing_loader.get_glue_job_hourly_price(
            execution_class=str(key[4]) if len(key) > 4 else "STANDARD",
            dpu_minutes=int(key[5]) if len(key) > 5 else 0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AWSGlue",
            usage_type="ETL-DPU-Hour",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "glue_crawler":
        rate = pricing_loader.get_glue_crawler_hourly_price(
            dpu_minutes=int(key[4]) if len(key) > 4 else 0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AWSGlue",
            usage_type="Crawler-DPU-Hour",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc == "glue_catalog":
        rate = pricing_loader.get_glue_catalog_hourly_price(
            stored_objects=int(key[4]) if len(key) > 4 else 0,
            monthly_requests=int(key[5]) if len(key) > 5 else 0,
            region=interval.region,
        )
        return _IntervalCURMetadata(
            product_code="AWSGlue",
            usage_type="Catalog-Storage",
            base_rate=rate,
            base_cost=rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    if svc in ("aurora_cluster", "aurora_instance"):
        items = _aurora_line_items(interval, pricing_loader)
        rate = float(sum((item.cost for item in items), Decimal("0")))
        is_cluster = svc == "aurora_cluster"
        return _IntervalCURMetadata(
            product_code="AmazonRDS",
            usage_type=items[0].usage_type if items else "",
            base_rate=rate,
            base_cost=rate,
            instance_type="" if is_cluster else key[5],
            region=interval.region,
            lb_type="",
            volume_type=key[5] if is_cluster else "",
            memory_size="",
            billing_mode="",
        )

    if svc == "data_transfer":
        gb_per_hour = float(key[3]) if len(key) > 3 else 0.0
        from_region = str(key[6]) if len(key) > 6 else interval.region
        to_region = str(key[7]) if len(key) > 7 else interval.region
        if from_region == to_region:
            usage_type = regional("DataTransfer-Regional-Bytes", interval.region)
            rate = pricing_loader.get_regional_data_transfer_rate(interval.region)
        else:
            outbound = interval.region == from_region
            other_region = to_region if outbound else from_region
            usage_type = inter_region_transfer(interval.region, other_region, outbound=outbound)
            # Only the sending region pays.
            rate = (
                pricing_loader.get_inter_region_data_transfer_rate(from_region, to_region)
                if outbound
                else 0.0
            )
        return _IntervalCURMetadata(
            product_code="AmazonEC2",
            usage_type=usage_type,
            base_rate=rate,
            base_cost=gb_per_hour * rate,
            instance_type="",
            region=interval.region,
            lb_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
        )

    # Generic fallback
    return _IntervalCURMetadata(
        product_code=f"Amazon{interval.resource_type.upper()}",
        usage_type="Usage",
        base_rate=0.0,
        base_cost=0.0,
        instance_type="",
        region=interval.region,
        lb_type="",
        volume_type="",
        memory_size="",
        billing_mode="",
    )


def get_interval_line_items(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
) -> list[LineItem]:
    """Resolve the billable line items for an interval, dropping empty components.

    The ``price_<svc>()`` methods always return every component a service can
    bill, with zero quantity where a component does not apply: gp3 IOPS and
    throughput at the free baseline, RDS backup storage inside the free
    allowance, ALB capacity units with no modelled traffic. AWS writes no CUR
    row for usage that did not happen, so a component with zero quantity (and
    so zero cost) is dropped here, once, for every renderer (CUR 2.0, FOCUS,
    ground truth and the commitment allocators). Zero-cost rows with real usage,
    such as free-tier usage, are kept.

    A meter with monthly volume tiers is billed at the tiers in ``interval.tier_mixes``, as
    one item per tier.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        The interval's line items, minus components with no usage.
    """
    items = _priced_interval_line_items(interval, pricing_loader)
    if interval.tier_mixes:
        items = apply_tier_mixes(items, dict(interval.tier_mixes))
    return [item for item in items if item.quantity != 0]


def _priced_interval_line_items(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
) -> list[LineItem]:
    """Resolve the decomposed, usage-driven pricing line items for an interval.

    Companion to :func:`get_interval_cur_metadata`: that function resolves
    the interval's *descriptive* CUR attributes (product code, instance
    type, ...), which stay constant across an interval's line items. This
    function resolves the *priced* side -- real quantity, unit and rate per
    component -- by calling the same ``price_<svc>()`` methods
    ``ground_truth.py`` already uses, instead of the blended
    ``get_<svc>_hourly_price()`` wrapper ``get_interval_cur_metadata`` calls.
    Key parsing mirrors that function's branches exactly (same tuple
    positions), so keep the two in sync if ``extract_billing_key`` changes.

    Renderers must sum a resource-hour's line items to get its total cost;
    never read ``base_cost``/``base_rate`` off :func:`get_interval_cur_metadata`
    and also add these -- that double-bills.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        One or more :class:`~curgen.pricing.LineItem`, each with a real
        ``quantity``, ``unit`` and ``rate`` (``cost = quantity * rate``).
    """
    key = interval.key
    svc = interval.resource_type.lower().replace("-", "_")

    if svc == "ec2":
        instance_type = str(key[3]) if len(key) > 3 else "m5.large"
        # EC2 billing keys carry the platform at slots 4 and 5 (WP-16); every
        # other service's key is shorter, so it keeps the shared defaults.
        operating_system = str(key[4]) if len(key) > 4 else "Linux"
        tenancy = str(key[5]) if len(key) > 5 else "Shared"
        purchase_option, spot_multiplier, zone = _ec2_interval_purchase_fields(interval, key)
        if purchase_option == "spot":
            return pricing_loader.price_ec2(
                region=interval.region,
                instance_type=instance_type,
                operating_system=operating_system,
                tenancy=tenancy,
                purchase_option="spot",
                spot_price_multiplier=spot_multiplier,
                availability_zone=zone,
            )
        return pricing_loader.price_ec2(
            region=interval.region,
            instance_type=instance_type,
            operating_system=operating_system,
            tenancy=tenancy,
        )

    if svc == "capacity_reservation":
        return pricing_loader.price_capacity_reservation(
            region=interval.region,
            instance_type=str(key[3]),
            operating_system=str(key[4]),
            instance_count=int(key[6]),
            used_count=int(key[7]),
        )

    if svc == "elb":
        lb_type = str(key[3]) if len(key) > 3 else "application"
        lcu_hours = float(key[4]) if len(key) > 4 else 0.0
        return pricing_loader.price_elb(
            lb_type=lb_type, lcu_hours=lcu_hours, region=interval.region
        )

    if svc == "ebs_snapshot":
        return pricing_loader.price_ebs_snapshot(
            standard_gb=key[4],
            archive_gb=key[5],
            retrieval_gb=key[6],
            early_delete_gb_hours=key[7],
            region=interval.region,
        )

    if svc == "ebs":
        volume_type = str(key[3]) if len(key) > 3 else "gp3"
        size_gb = int(key[4]) if len(key) > 4 else 20
        iops = int(key[5]) if len(key) > 5 and key[5] is not None else 3000
        throughput = int(key[6]) if len(key) > 6 and key[6] is not None else 125
        return pricing_loader.price_ebs(
            volume_type=volume_type,
            size_gb=size_gb,
            iops=iops,
            throughput=throughput,
            region=interval.region,
        )

    if svc == "lambda":
        memory_mb = int(key[4]) if len(key) > 4 else 128
        invocations_per_hour = int(key[5]) if len(key) > 5 else 1000
        avg_duration_ms = int(key[6]) if len(key) > 6 else 100
        return pricing_loader.price_lambda(
            memory_mb=memory_mb,
            region=interval.region,
            estimated_invocations_per_hour=invocations_per_hour,
            avg_duration_ms=avg_duration_ms,
        )

    if svc == "dynamodb":
        billing_mode = str(key[3]) if len(key) > 3 else "PROVISIONED"
        rcu = int(key[4]) if len(key) > 4 else 5
        wcu = int(key[5]) if len(key) > 5 else 5
        storage_gb = float(key[6]) if len(key) > 6 else 1.0
        return pricing_loader.price_dynamodb(
            billing_mode=billing_mode,
            read_capacity_units=rcu,
            write_capacity_units=wcu,
            storage_gb=storage_gb,
            region=interval.region,
            # Slot 7 is present only for a table outside the Standard table class.
            table_class=str(key[7]) if len(key) > 7 else "STANDARD",
        )

    if svc in ("eks_cluster", "eks"):
        extended = bool(key[4]) if len(key) > 4 else False
        return pricing_loader.price_eks_cluster(region=interval.region, extended_support=extended)

    if svc in ("eks_nodegroup", "nodegroup"):
        instance_types = (
            list(key[4]) if len(key) > 4 and isinstance(key[4], (list, tuple)) else ["t3.medium"]
        )
        desired_size = int(key[5]) if len(key) > 5 else 2
        return pricing_loader.price_eks_nodegroup(
            instance_types=instance_types,
            desired_size=desired_size,
            region=interval.region,
        )

    if svc == "ecs_service":
        launch_type = str(key[4]) if len(key) > 4 else "FARGATE"
        running_count = int(key[5]) if len(key) > 5 else 1
        cpu = str(key[6]) if len(key) > 6 else "256"
        memory = str(key[7]) if len(key) > 7 else "512"
        return pricing_loader.price_ecs_service(
            cpu=cpu,
            memory=memory,
            desired_count=running_count,
            launch_type=launch_type,
            region=interval.region,
        )

    if svc == "ecs_task":
        launch_type = str(key[4]) if len(key) > 4 else "FARGATE"
        cpu_val = str(key[5]) if len(key) > 5 else "256"
        memory_val = str(key[6]) if len(key) > 6 else "512"
        return pricing_loader.price_ecs_fargate(
            cpu=cpu_val,
            memory=memory_val,
            region=interval.region,
            spot=(launch_type == "FARGATE_SPOT"),
        )

    if svc == "elasticache":
        engine = str(key[4]) if len(key) > 4 else "redis"
        node_type = str(key[5]) if len(key) > 5 else "cache.t3.micro"
        num_cache_nodes = int(key[6]) if len(key) > 6 else 1
        return pricing_loader.price_elasticache(
            node_type=node_type,
            engine=engine,
            num_nodes=num_cache_nodes,
            region=interval.region,
        )

    if svc == "redshift":
        node_type = str(key[4]) if len(key) > 4 else "dc2.large"
        number_of_nodes = int(key[5]) if len(key) > 5 else 1
        return pricing_loader.price_redshift(
            node_type=node_type,
            number_of_nodes=number_of_nodes,
            region=interval.region,
        )

    if svc == "opensearch":
        instance_type = str(key[4]) if len(key) > 4 else "m5.large.search"
        instance_count = int(key[5]) if len(key) > 5 else 1
        ebs_volume_size = int(key[6]) if len(key) > 6 else 20
        ebs_volume_type = str(key[7]) if len(key) > 7 else "gp3"
        dedicated_master_enabled = bool(key[8]) if len(key) > 8 else False
        dedicated_master_type = str(key[9]) if len(key) > 9 and key[9] is not None else None
        dedicated_master_count = int(key[10]) if len(key) > 10 else 0
        return pricing_loader.price_opensearch(
            instance_type=instance_type,
            instance_count=instance_count,
            ebs_volume_size=ebs_volume_size,
            region=interval.region,
            ebs_volume_type=ebs_volume_type,
            dedicated_master_enabled=dedicated_master_enabled,
            dedicated_master_type=dedicated_master_type,
            dedicated_master_count=dedicated_master_count,
        )

    if svc == "rds":
        engine = str(key[4]) if len(key) > 4 else "mysql"
        db_instance_class = str(key[5]) if len(key) > 5 else "db.t3.medium"
        allocated_storage = int(key[6]) if len(key) > 6 else 20
        storage_type = str(key[7]) if len(key) > 7 else "gp2"
        iops_val = int(key[8]) if len(key) > 8 and key[8] is not None else None
        multi_az = bool(key[9]) if len(key) > 9 else False
        engine_version = str(key[10]) if len(key) > 10 else "8.0"
        extended = bool(key[11]) if len(key) > 11 else False
        tier = str(key[12]) if len(key) > 12 else "yr1_yr2"
        rds_state = key[1] if len(key) > 1 else RDSState.AVAILABLE
        items = pricing_loader.price_rds(
            engine=engine,
            db_instance_class=db_instance_class,
            allocated_storage=allocated_storage,
            storage_type=storage_type,
            iops=iops_val,
            multi_az=multi_az,
            region=interval.region,
            extended_support=extended,
            extended_support_tier=tier,
            engine_version=engine_version,
        )
        return filter_rds_items_for_state(items, rds_state)

    if svc in ("aurora_cluster", "aurora_instance"):
        return _aurora_line_items(interval, pricing_loader)

    if svc == "sqs":
        fifo_queue = bool(key[4]) if len(key) > 4 else False
        monthly_requests = int(key[5]) if len(key) > 5 else 0
        return pricing_loader.price_sqs(
            fifo_queue=fifo_queue,
            monthly_requests=monthly_requests,
            region=interval.region,
        )

    if svc == "sns":
        fifo_topic = bool(key[4]) if len(key) > 4 else False
        monthly_notifications = int(key[5]) if len(key) > 5 else 0
        return pricing_loader.price_sns(
            monthly_notifications=monthly_notifications,
            region=interval.region,
            fifo_topic=fifo_topic,
        )

    if svc == "s3":
        charges = s3_storage.charges_from_key(key)
        if charges:
            return pricing_loader.price_s3_charges(charges, region=interval.region)
        usage = s3_storage.usage_from_key(key)
        return pricing_loader.price_s3(**usage._asdict(), region=interval.region)

    if svc in ("natgateway", "nat_gateway"):
        data_processed_gb = float(key[4]) if len(key) > 4 else 0.0
        return pricing_loader.price_natgateway(
            data_processed_gb=data_processed_gb,
            region=interval.region,
        )

    if svc == "public_ipv4":
        return pricing_loader.price_public_ipv4(address_status=str(key[4]), region=interval.region)

    if svc == "vpc_endpoint":
        return pricing_loader.price_vpc_endpoint(
            availability_zone_count=int(key[4]),
            gb_per_hour=float(key[5]),
            region=interval.region,
        )

    if svc == "transit_gateway_attachment":
        return pricing_loader.price_transit_gateway_attachment(
            gb_per_hour=float(key[4]), region=interval.region
        )

    if svc == "cloudwatch_metrics":
        metric_count, monthly_requests, monthly_metrics_requested = key[4:]
        return pricing_loader.price_cloudwatch_metrics(
            metric_count=metric_count,
            monthly_requests=monthly_requests,
            monthly_metrics_requested=monthly_metrics_requested,
            region=interval.region,
        )

    if svc == "cloudwatch_alarm":
        alarm_type, metric_count = key[4:]
        return pricing_loader.price_cloudwatch_alarm(
            alarm_type=alarm_type, metric_count=metric_count, region=interval.region
        )

    if svc == "cloudwatch_dashboard":
        (metric_count,) = key[4:]
        return pricing_loader.price_cloudwatch_dashboard(metric_count=metric_count)

    if svc in ("cloudwatchlogs", "cloudwatch_logs", "logs"):
        stored_bytes = int(key[4]) if len(key) > 4 else 0
        ingested_bytes = int(key[5]) if len(key) > 5 else 0
        stored_gb = stored_bytes / (1024.0**3)
        ingested_gb = ingested_bytes / (1024.0**3)
        return pricing_loader.price_cloudwatchlogs(
            stored_gb=stored_gb,
            ingested_gb_per_month=ingested_gb,
            region=interval.region,
        )

    if svc == "cloudfront":
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        dt_gb = float(key[6]) if len(key) > 6 else 0.0
        return pricing_loader.price_cloudfront(
            monthly_requests=monthly_reqs,
            data_transfer_gb=dt_gb,
            region=interval.region,
        )

    if svc in ("secretsmanager", "secrets_manager"):
        monthly_api_calls = int(key[4]) if len(key) > 4 else 0
        return pricing_loader.price_secretsmanager(
            monthly_api_calls=monthly_api_calls,
            region=interval.region,
        )

    if svc == "kms":
        key_spec = str(key[4]) if len(key) > 4 else "SYMMETRIC_DEFAULT"
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        key_manager = str(key[6]) if len(key) > 6 else "CUSTOMER"
        return pricing_loader.price_kms(
            key_spec=key_spec,
            monthly_requests=monthly_reqs,
            key_manager=key_manager,
            region=interval.region,
        )

    if svc in ("apigateway", "api_gateway"):
        api_type = str(key[4]) if len(key) > 4 else "REST"
        monthly_reqs = int(key[5]) if len(key) > 5 else 0
        return pricing_loader.price_apigateway(
            api_type=api_type,
            monthly_requests=monthly_reqs,
            region=interval.region,
        )

    if svc == "bedrock":
        provider = str(key[4]) if len(key) > 4 else "Amazon"
        model_id = str(key[5]) if len(key) > 5 else "Nova 2.0 Lite"
        tier = str(key[6]) if len(key) > 6 else "standard"
        hourly_in = int(key[7]) if len(key) > 7 else 0
        hourly_out = int(key[8]) if len(key) > 8 else 0
        hourly_cr = int(key[9]) if len(key) > 9 else 0
        hourly_cw = int(key[10]) if len(key) > 10 else 0
        return pricing_loader.price_bedrock(
            provider=provider,
            model=model_id,
            tier=tier,
            input_tokens_per_hour=hourly_in,
            output_tokens_per_hour=hourly_out,
            cache_read_tokens_per_hour=hourly_cr,
            cache_write_tokens_per_hour=hourly_cw,
            region=interval.region,
        )

    if svc == "sagemaker_endpoint" or svc == "sagemaker_notebook" or svc == "sagemaker_job":
        return pricing_loader.price_sagemaker(
            instance_type=str(key[5]),
            use=str(key[4]),
            instance_count=int(key[6]),
            region=interval.region,
        )

    if svc == "athena_workgroup":
        return pricing_loader.price_athena_workgroup(
            monthly_tb_scanned=float(key[4]) if len(key) > 4 else 0.0,
            region=interval.region,
        )

    if svc == "athena_capacity_reservation":
        return pricing_loader.price_athena_capacity_reservation(
            dpus=int(key[4]) if len(key) > 4 else 0,
            region=interval.region,
        )

    if svc == "glue_job":
        return pricing_loader.price_glue_job(
            execution_class=str(key[4]) if len(key) > 4 else "STANDARD",
            dpu_minutes=int(key[5]) if len(key) > 5 else 0,
            region=interval.region,
        )

    if svc == "glue_crawler":
        return pricing_loader.price_glue_crawler(
            dpu_minutes=int(key[4]) if len(key) > 4 else 0,
            region=interval.region,
        )

    if svc == "glue_catalog":
        return pricing_loader.price_glue_catalog(
            stored_objects=int(key[4]) if len(key) > 4 else 0,
            monthly_requests=int(key[5]) if len(key) > 5 else 0,
            region=interval.region,
        )

    if svc == "data_transfer":
        return pricing_loader.price_data_transfer(
            gb_per_hour=float(key[3]) if len(key) > 3 else 0.0,
            region=interval.region,
            from_region=str(key[6]) if len(key) > 6 else interval.region,
            to_region=str(key[7]) if len(key) > 7 else interval.region,
        )

    # Generic fallback: no price_<svc>() exists for this resource type, so
    # wrap the blended rate as a single passthrough item rather than
    # silently pricing at zero.
    meta = get_interval_cur_metadata(interval, pricing_loader)
    return [
        LineItem(
            usage_type=meta.usage_type,
            operation="",
            unit="Hrs",
            quantity=Decimal("1"),
            rate=Decimal(str(meta.base_rate)),
        )
    ]


@dataclass(frozen=True)
class _IntervalFocusMetadata:
    """Resolved vendor-neutral FOCUS attributes and base pricing for an interval.

    Deliberately excludes ``usage_type`` and ``operation``: those are CUR
    (AWS) vocabulary and must not leak into a FOCUS renderer. ``product_code``
    is kept because it is the input AWS's own FOCUS mapping names a service
    after, not because a renderer should emit it.
    """

    service_name: str
    service_category: str
    service_subcategory: str
    product_code: str
    resource_type: str
    region: str
    base_cost: float
    consumed_unit: str
    pricing_unit: str


def get_interval_focus_metadata(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
    product_code: str | None = None,
) -> _IntervalFocusMetadata:
    """Resolve vendor-neutral FOCUS attributes and base pricing for an interval.

    Reuses :func:`get_interval_cur_metadata`'s per-service pricing resolution
    internally (same module, not exported to renderers) but strips away
    CUR-vocabulary fields (``usage_type``) before returning, so a FOCUS
    renderer importing only this function never has access to
    AWS-line-item-shaped data. The service identity comes from the AWS product
    code the interval bills under, the same mapping AWS's own FOCUS export
    uses, so every row billed under ``AmazonEC2`` -- EBS volumes and NAT
    Gateways included -- names the same service.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        product_code: The interval's already-resolved CUR product code, when
            the caller has it. ``None`` re-resolves it from ``pricing_loader``.

    Returns:
        The resolved vendor-neutral per-interval FOCUS metadata.
    """
    cur_meta = get_interval_cur_metadata(interval, pricing_loader)
    resolved_code = cur_meta.product_code if product_code is None else product_code
    service = focus_service_info(resolved_code)
    return _IntervalFocusMetadata(
        service_name=service.name,
        service_category=service.category,
        service_subcategory=service.subcategory,
        product_code=resolved_code,
        resource_type=interval.resource_type,
        region=interval.region,
        base_cost=cur_meta.base_cost,
        consumed_unit="Hours",
        pricing_unit="Hours",
    )


def hourly_expansion_anchor_expr(start_time_col: str = "start_time") -> pl.Expr:
    """Build the ``start_hour`` anchor expression for hourly expansion.

    Anchors at the first hour boundary at or after ``start_time``, not the
    truncated hour containing it. A mid-hour start (e.g. a resource going
    ``pending`` -> ``running`` seconds after the hour tick) never bills the
    hour it lands in, matching ground truth's hourly checkpoint, which
    snapshots state at the boundary itself (before the transition) and so
    drops that partial hour rather than prorating it. Boundary-exact starts
    are unaffected.
    """
    truncated = pl.col(start_time_col).dt.truncate("1h")
    return (
        pl.when(pl.col(start_time_col) == truncated)
        .then(truncated)
        .otherwise(truncated + pl.duration(hours=1))
    )


def _evaluate_varying_cost_expr(
    interval: BillingInterval,
    meta: _IntervalCURMetadata,
    spec: UsageGeneratorSpec,
    pricing_loader: PricingLoader,
) -> tuple[pl.Expr, pl.Expr]:
    """Build expressions for (cost, rate) when an interval carries a UsageGeneratorSpec."""
    qty_expr = spec.evaluate_expr("hour_offset")
    target = spec.target_attribute.lower()
    svc = interval.resource_type.lower().replace("-", "_")

    if spec.unit_rate is not None:
        cost_expr = qty_expr * pl.lit(float(spec.unit_rate))
        return cost_expr, cost_expr

    if svc == "s3":
        storage_class = str(interval.key[3]) if len(interval.key) > 3 else "STANDARD"
        unit_rate = pricing_loader.get_s3_hourly_price(
            storage_class=storage_class,
            storage_gb=1.0,
            region=interval.region,
        )
        if target in ("storage_bytes", "bytes", "usage") and (
            spec.base_value >= 1024 or spec.growth_rate >= 1024
        ):
            gb_expr = qty_expr / (1024.0**3)
        else:
            gb_expr = qty_expr
        cost_expr = gb_expr * pl.lit(float(unit_rate))
        return cost_expr, cost_expr

    if svc == "lambda":
        memory_mb = int(interval.key[4]) if len(interval.key) > 4 else 128
        avg_duration_ms = int(interval.key[6]) if len(interval.key) > 6 else 100
        unit_rate = pricing_loader.get_lambda_hourly_price(
            memory_mb=memory_mb,
            region=interval.region,
            estimated_invocations_per_hour=1,
            avg_duration_ms=avg_duration_ms,
        )
        cost_expr = qty_expr * pl.lit(float(unit_rate))
        return cost_expr, cost_expr

    if target in ("multiplier", "factor", "pct"):
        cost_expr = pl.lit(float(meta.base_cost)) * qty_expr
        return cost_expr, cost_expr

    if meta.base_cost > 0.0 and spec.base_value > 0.0:
        unit_rate = meta.base_cost / spec.base_value
        cost_expr = qty_expr * pl.lit(float(unit_rate))
        return cost_expr, cost_expr

    cost_expr = qty_expr
    return cost_expr, cost_expr


def expand_intervals_to_hours(
    intervals: Sequence[BillingInterval],
    pricing_loader: PricingLoader | None = None,
    generator_specs: Mapping[str, UsageGeneratorSpec] | None = None,
    sort_columns: Sequence[str] | None = None,
) -> pl.DataFrame:
    """Expand billing intervals into hourly CUR rows using Polars vectorized expressions.

    Args:
        intervals: Sequence of closed `BillingInterval`s.
        pricing_loader: Optional loader for AWS pricing data. If omitted, default is used.
        generator_specs: Optional dictionary of `UsageGeneratorSpec`s keyed by `resource_id`.
        sort_columns: Optional explicit list of columns to sort by before returning.

    Returns:
        A Polars DataFrame containing the expanded hourly records matching legacy CUR columns.
    """
    # 1. Filter to billable intervals with non-zero duration
    billable = [i for i in intervals if i.is_billable and i.start_time < i.end_time]
    if not billable:
        return pl.DataFrame(schema=dict.fromkeys(CUR_COLUMNS, pl.String))

    loader = pricing_loader if pricing_loader is not None else PricingLoader()

    steady_records: dict[str, list[Any]] = {
        "resource_id": [],
        "account_id": [],
        "start_time": [],
        "end_time": [],
        "product_code": [],
        "usage_type": [],
        "unblended_cost": [],
        "unblended_rate": [],
        "instance_type": [],
        "region": [],
        "lb_type": [],
        "volume_type": [],
        "memory_size": [],
        "billing_mode": [],
    }

    varying_dfs: list[pl.DataFrame] = []

    # 2. Separate into steady intervals vs varying intervals with generator specs
    for interval in billable:
        spec = getattr(interval, "generator_spec", None) or (
            generator_specs.get(interval.resource_id) if generator_specs else None
        )
        meta = get_interval_cur_metadata(interval, loader)

        if interval.resource_type.lower().replace("-", "_") in (
            "rds",
            "aurora_cluster",
            "aurora_instance",
        ):
            # RDS decomposes into instance hour, storage, IOPS, backup and
            # Extended Support line items, and a stopped instance drops the
            # instance-hour/Support rows while keeping storage and IOPS. Emit
            # one legacy row per remaining line item so it agrees with the
            # modern renderers.
            for item in get_interval_line_items(interval, loader):
                steady_records["resource_id"].append(interval.resource_id)
                steady_records["account_id"].append(interval.account_id)
                steady_records["start_time"].append(interval.start_time)
                steady_records["end_time"].append(interval.end_time)
                steady_records["product_code"].append(meta.product_code)
                steady_records["usage_type"].append(item.usage_type)
                steady_records["unblended_cost"].append(f"{float(item.cost):.10f}")
                steady_records["unblended_rate"].append(f"{float(item.rate):.10f}")
                steady_records["instance_type"].append(meta.instance_type)
                steady_records["region"].append(meta.region)
                steady_records["lb_type"].append(meta.lb_type)
                steady_records["volume_type"].append(meta.volume_type)
                steady_records["memory_size"].append(meta.memory_size)
                steady_records["billing_mode"].append(meta.billing_mode)
        elif spec is None:
            steady_records["resource_id"].append(interval.resource_id)
            steady_records["account_id"].append(interval.account_id)
            steady_records["start_time"].append(interval.start_time)
            steady_records["end_time"].append(interval.end_time)
            steady_records["product_code"].append(meta.product_code)
            steady_records["usage_type"].append(meta.usage_type)
            steady_records["unblended_cost"].append(f"{meta.base_cost:.10f}")
            steady_records["unblended_rate"].append(f"{meta.base_rate:.10f}")
            steady_records["instance_type"].append(meta.instance_type)
            steady_records["region"].append(meta.region)
            steady_records["lb_type"].append(meta.lb_type)
            steady_records["volume_type"].append(meta.volume_type)
            steady_records["memory_size"].append(meta.memory_size)
            steady_records["billing_mode"].append(meta.billing_mode)
        else:
            var_df = pl.DataFrame(
                {
                    "resource_id": [interval.resource_id],
                    "account_id": [interval.account_id],
                    "start_time": [interval.start_time],
                    "end_time": [interval.end_time],
                    "product_code": [meta.product_code],
                    "usage_type": [meta.usage_type],
                    "instance_type": [meta.instance_type],
                    "region": [meta.region],
                    "lb_type": [meta.lb_type],
                    "volume_type": [meta.volume_type],
                    "memory_size": [meta.memory_size],
                    "billing_mode": [meta.billing_mode],
                }
            )

            # Vectorized hourly expansion
            var_expanded = (
                var_df.with_columns(start_hour=hourly_expansion_anchor_expr())
                .with_columns(
                    usage_start=pl.datetime_ranges(
                        "start_hour",
                        "end_time",
                        interval="1h",
                        closed="left",
                    )
                )
                .explode("usage_start", empty_as_null=False)
                .drop_nulls("usage_start")
                .with_columns(
                    usage_end=pl.col("usage_start") + pl.duration(hours=1),
                    hour_offset=(pl.col("usage_start") - pl.col("start_hour")).dt.total_hours(),
                )
            )

            cost_expr, rate_expr = _evaluate_varying_cost_expr(interval, meta, spec, loader)
            var_expanded = var_expanded.with_columns(
                unblended_cost=cost_expr.map_elements(
                    lambda x: f"{float(x):.10f}", return_dtype=pl.String
                ),
                unblended_rate=rate_expr.map_elements(
                    lambda x: f"{float(x):.10f}", return_dtype=pl.String
                ),
            )
            varying_dfs.append(var_expanded)

    # 3. Vectorized expansion of steady intervals
    expanded_parts: list[pl.DataFrame] = []
    if steady_records["resource_id"]:
        steady_df = pl.DataFrame(steady_records)
        steady_expanded = (
            steady_df.with_columns(start_hour=hourly_expansion_anchor_expr())
            .with_columns(
                usage_start=pl.datetime_ranges(
                    "start_hour",
                    "end_time",
                    interval="1h",
                    closed="left",
                )
            )
            .explode("usage_start", empty_as_null=False)
            .drop_nulls("usage_start")
            .with_columns(
                usage_end=pl.col("usage_start") + pl.duration(hours=1),
            )
        )
        expanded_parts.append(steady_expanded)

    if varying_dfs:
        for vdf in varying_dfs:
            # Keep common columns
            v_common = vdf.select(
                "resource_id",
                "account_id",
                "start_time",
                "end_time",
                "product_code",
                "usage_type",
                "unblended_cost",
                "unblended_rate",
                "instance_type",
                "region",
                "lb_type",
                "volume_type",
                "memory_size",
                "billing_mode",
                "start_hour",
                "usage_start",
                "usage_end",
            )
            expanded_parts.append(v_common)

    if not expanded_parts:
        return pl.DataFrame(schema=dict.fromkeys(CUR_COLUMNS, pl.String))

    full_df = pl.concat(expanded_parts)

    # 4. Hoist ISO timestamp formatting: pre-compute formatted strings for unique hour timestamps
    unique_start_dts = full_df["usage_start"].unique().to_list()
    unique_end_dts = full_df["usage_end"].unique().to_list()
    distinct_dts = set(unique_start_dts)
    distinct_dts.update(unique_end_dts)

    ts_lut: dict[datetime, str] = {dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ") for dt in distinct_dts}

    # 5. Populate the exact legacy CUR columns
    result_df = full_df.with_columns(
        pl.col("usage_start").replace_strict(ts_lut).alias("lineItem/UsageStartDate"),
        pl.col("usage_end").replace_strict(ts_lut).alias("lineItem/UsageEndDate"),
    ).select(
        pl.col("lineItem/UsageStartDate"),
        pl.col("lineItem/UsageEndDate"),
        pl.col("resource_id").alias("lineItem/ResourceId"),
        pl.col("account_id").alias("lineItem/UsageAccountId"),
        pl.col("product_code").alias("lineItem/ProductCode"),
        pl.col("usage_type").alias("lineItem/UsageType"),
        pl.col("unblended_cost").alias("lineItem/UnblendedCost"),
        pl.col("unblended_rate").alias("lineItem/UnblendedRate"),
        pl.col("instance_type").alias("product/instanceType"),
        pl.col("region").alias("product/region"),
        pl.col("lb_type").alias("product/loadBalancerType"),
        pl.col("volume_type").alias("product/volumeType"),
        pl.col("memory_size").alias("product/memorySize"),
        pl.col("billing_mode").alias("product/billingMode"),
    )

    # 6. Explicit deterministic sort before output
    sort_by = (
        list(sort_columns)
        if sort_columns is not None
        else [
            "lineItem/UsageStartDate",
            "lineItem/ResourceId",
            "lineItem/UsageType",
            "lineItem/ProductCode",
        ]
    )
    return result_df.sort(sort_by)
