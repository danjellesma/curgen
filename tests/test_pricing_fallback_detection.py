"""A price the artifact does not have bills at a documented default, and says so once.

``PricingLoader`` substitutes a default when a region or key is missing. The run keeps going, so
the substitution must be recorded in ``PricingLoader.fallbacks`` (which the manifest and
``--strict`` read) even when the price itself is served from the loader's cache, and must not be
recorded when the artifact does have the price.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import load_scenario

GOLDEN_SCENARIO = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)
NOWHERE = "xx-nowhere-1"
MONTH = 730.0


@pytest.fixture
def loader() -> PricingLoader:
    return PricingLoader()


#: ``(service, price call, expected hourly price at the default rates, keys recorded)``.
UNPRICED_REGION: list[tuple[str, Callable[[PricingLoader], float], float, list[str]]] = [
    (
        "ec2",
        lambda p: p.get_hourly_price("ec2", NOWHERE, "m5.large"),
        0.10,
        ["m5.large.hourly_price"],
    ),
    (
        "ebs",
        lambda p: p.get_ebs_hourly_price("gp3", 100, region=NOWHERE),
        100 * 0.08 / MONTH,
        ["gp3.gb_month_price"],
    ),
    (
        "lambda",
        lambda p: p.get_lambda_hourly_price(1024, NOWHERE, 1000, 100),
        1000 * 0.0000002 + 1000 * 0.1 * 0.0000166667,
        ["pricing.request_price_per_request", "pricing.duration_price_per_gb_second"],
    ),
    (
        "dynamodb",
        lambda p: p.get_dynamodb_hourly_price("PROVISIONED", 5, 5, 10.0, NOWHERE),
        5 * 0.00013 + 5 * 0.00065 + 10 * 0.000342,
        [
            "storage.gb_per_hour",
            "provisioned.write_capacity_unit_per_hour",
            "provisioned.read_capacity_unit_per_hour",
        ],
    ),
    (
        "elb",
        lambda p: p.get_elb_hourly_price("application", NOWHERE, lcu_hours=2.0),
        0.0225 + 2 * 0.008,
        ["application.hourly_price", "application.lcu_hour_price"],
    ),
    (
        "eks",
        lambda p: p.get_eks_cluster_hourly_price(NOWHERE),
        0.10,
        ["cluster.hourly_price"],
    ),
    (
        "ecs",
        lambda p: p.get_ecs_fargate_hourly_price(cpu="1024", memory="2048", region=NOWHERE),
        0.04048 + 2 * 0.004445,
        ["fargate.cpu_per_vcpu_hour", "fargate.memory_per_gb_hour"],
    ),
    (
        "elasticache",
        lambda p: p.get_elasticache_hourly_price("cache.t3.micro", "redis", 2, NOWHERE),
        2 * 0.017,
        ["redis.cache.t3.micro.hourly_price"],
    ),
    (
        "redshift",
        lambda p: p.get_redshift_hourly_price("dc2.large", 2, NOWHERE),
        2 * 0.25,
        ["on_demand.dc2.large.hourly_price"],
    ),
    (
        "sqs",
        lambda p: p.get_sqs_hourly_price(True, 1_000_000, NOWHERE),
        0.50 / MONTH,
        ["fifo.requests_per_million"],
    ),
    (
        "sns",
        lambda p: p.get_sns_hourly_price(1_000_000, NOWHERE),
        0.50 / MONTH,
        ["publish.standard_per_million"],
    ),
    (
        "s3",
        lambda p: p.get_s3_hourly_price("STANDARD", 1000.0, NOWHERE),
        1000 * 0.023 / MONTH,
        ["storage.STANDARD.per_gb_month"],
    ),
    (
        "natgateway",
        lambda p: p.get_natgateway_hourly_price(100.0, NOWHERE),
        0.045 + 100 * 0.045,
        ["hourly_price", "data_processing_per_gb"],
    ),
    (
        "cloudwatchlogs",
        lambda p: p.get_cloudwatchlogs_hourly_price(100.0, 50.0, NOWHERE),
        (100 * 0.03 + 50 * 0.50) / MONTH,
        ["ingestion_per_gb", "storage_per_gb_month"],
    ),
    (
        "kms",
        lambda p: p.get_kms_hourly_price("RSA_2048", 100_000, NOWHERE),
        (1.00 + 10 * 0.15) / MONTH,
        ["key_per_month", "asymmetric_requests_per_10000"],
    ),
    (
        "apigateway",
        lambda p: p.get_apigateway_hourly_price("REST", 1_000_000, NOWHERE),
        3.50 / MONTH,
        ["REST.requests_per_million"],
    ),
    (
        "secretsmanager",
        lambda p: p.get_secretsmanager_hourly_price(100_000, NOWHERE),
        (0.40 + 10 * 0.05) / MONTH,
        ["secret_per_month", "api_calls_per_10000"],
    ),
    (
        "athena",
        lambda p: p.get_athena_workgroup_hourly_price(146, NOWHERE),
        146 * 5.00 / MONTH,
        ["data_scanned_per_tb"],
    ),
    (
        "glue",
        lambda p: (
            p.get_glue_job_hourly_price("STANDARD", 600, NOWHERE)
            + p.get_glue_job_hourly_price("FLEX", 300, NOWHERE)
            + p.get_glue_crawler_hourly_price(30, NOWHERE)
            + p.get_glue_catalog_hourly_price(200_000, 3_000_000, NOWHERE)
        ),
        10 * 0.44 + 5 * 0.29 + 0.5 * 0.44 + (2 * 1.00 + 3 * 1.00) / MONTH,
        [
            "etl_per_dpu_hour",
            "etl_flex_per_dpu_hour",
            "crawler_per_dpu_hour",
            "catalog.storage_per_100000_objects_month",
            "catalog.requests_per_million",
        ],
    ),
]


@pytest.mark.parametrize(
    ("service", "price", "expected", "keys"),
    UNPRICED_REGION,
    ids=[case[0] for case in UNPRICED_REGION],
)
def test_unpriced_region_bills_the_documented_defaults(
    loader: PricingLoader,
    service: str,
    price: Callable[[PricingLoader], float],
    expected: float,
    keys: list[str],
) -> None:
    """Every component is still billed, and each missing key is recorded once."""
    assert price(loader) == pytest.approx(expected)
    assert sorted(loader.fallbacks) == sorted((service, NOWHERE, key) for key in keys)


@pytest.mark.parametrize(
    ("region", "instance_type", "reason"),
    [
        pytest.param(NOWHERE, "m5.large", "region absent", id="region"),
        pytest.param("us-east-1", "m5.larg", "key absent: m5.larg", id="typo"),
    ],
)
def test_warning_says_whether_the_region_or_the_key_is_missing(
    loader: PricingLoader,
    caplog: pytest.LogCaptureFixture,
    region: str,
    instance_type: str,
    reason: str,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert loader.get_hourly_price("ec2", region, instance_type) == 0.10
    assert loader.fallbacks == [("ec2", region, f"{instance_type}.hourly_price")]
    assert reason in caplog.text


#: ``(call, path of the value to corrupt, expected price, recorded fallback)``.
CORRUPT_VALUES: list[
    tuple[Callable[[PricingLoader], float], tuple[str, ...], float, tuple[str, str, str]]
] = [
    (
        lambda p: p.get_eks_nodegroup_hourly_price(["t3.medium"], 2, "us-east-1"),
        ("services", "ec2", "us-east-1", "t3.medium", "hourly_price"),
        2 * 0.10,
        ("ec2", "us-east-1", "t3.medium.hourly_price"),
    ),
    (
        lambda p: p.get_eks_cluster_hourly_price("us-east-1"),
        ("services", "eks", "us-east-1", "cluster", "hourly_price"),
        0.10,
        ("eks", "us-east-1", "cluster.hourly_price"),
    ),
    (
        lambda p: p.get_regional_data_transfer_rate("us-east-1"),
        ("data_transfer", "regional_per_gb"),
        0.01,
        ("data_transfer", "us-east-1", "data_transfer.regional_per_gb"),
    ),
]


@pytest.mark.parametrize("value", ["bad", None, "delete"])
@pytest.mark.parametrize(
    ("price", "path", "expected", "recorded"),
    CORRUPT_VALUES,
    ids=["eks-nodegroup", "eks-cluster", "data-transfer"],
)
def test_unusable_value_bills_the_default(
    loader: PricingLoader,
    price: Callable[[PricingLoader], float],
    path: tuple[str, ...],
    expected: float,
    recorded: tuple[str, str, str],
    value: str | None,
) -> None:
    node: dict[str, Any] = loader.pricing_data
    for key in path[:-1]:
        node = node[key]
    if value == "delete":
        del node[path[-1]]
    else:
        node[path[-1]] = value
    assert price(loader) == pytest.approx(expected)
    assert loader.fallbacks == [recorded]


#: ``(call, path of one price it reads within the region, position and default rate of the
#: line item that price is for)``.
ONE_PRICE_OF_SEVERAL: list[
    tuple[Callable[[PricingLoader], list[LineItem]], tuple[str, ...], int, str]
] = [
    (
        lambda p: p.price_dynamodb("PAY_PER_REQUEST", 5, 5, 10),
        ("dynamodb", "on_demand", "write_request_per_million"),
        1,
        "0.000000625",
    ),
    (
        lambda p: p.price_kms("SYMMETRIC_DEFAULT", 1000, key_manager="AWS"),
        ("kms", "requests_per_10000"),
        0,
        "0.000003",
    ),
    (
        lambda p: p.price_s3("STANDARD", 100, put_requests=1, get_requests=1, data_transfer_gb=1),
        ("s3", "requests", "get_per_1000"),
        2,
        "0.0000004",
    ),
    (
        lambda p: p.price_rds("mysql", "db.m5.large", 100, "gp3"),
        ("rds", "storage", "gp3_per_gb_month"),
        1,
        "0.115",
    ),
    (
        lambda p: p.price_apigateway("REST", 1000),
        ("apigateway", "REST", "requests_per_million"),
        0,
        "0.0000035",
    ),
    (
        lambda p: p.price_ebs("gp3", 100, 6000, 300),
        ("ebs", "gp3", "gb_month_price"),
        0,
        "0.08",
    ),
]


@pytest.mark.parametrize("value", ["bad", None, float("nan")])
@pytest.mark.parametrize(
    ("price", "path", "position", "default"),
    ONE_PRICE_OF_SEVERAL,
    ids=[".".join(path) for _, path, _, _ in ONE_PRICE_OF_SEVERAL],
)
def test_an_unusable_price_affects_only_its_own_line_item(
    price: Callable[[PricingLoader], list[LineItem]],
    path: tuple[str, ...],
    position: int,
    default: str,
    value: object,
) -> None:
    """The item keeps its usage type and quantity, and the fallback names the bad price."""
    expected = price(PricingLoader())
    expected[position] = replace(expected[position], rate=Decimal(default))

    loader = PricingLoader()
    service, *keys = path
    node: dict[str, Any] = loader.pricing_data["services"][service]["us-east-1"]
    for key in keys[:-1]:
        node = node[key]
    node[keys[-1]] = value

    assert price(loader) == expected
    assert loader.fallbacks == [(service, "us-east-1", ".".join(keys))]


@pytest.mark.parametrize(
    ("price", "service", "path"),
    [
        (
            lambda p: p.price_cloudfront(1000, 100),
            "cloudfront",
            ("data_transfer_next_40tb_per_gb",),
        ),
        (
            lambda p: p.price_s3("STANDARD", 100, data_transfer_gb=1),
            "s3",
            ("data_transfer", "out_per_gb_above", "10240"),
        ),
    ],
    ids=["cloudfront", "s3"],
)
def test_a_volume_tier_without_a_usable_rate_is_left_out(
    price: Callable[[PricingLoader], list[LineItem]], service: str, path: tuple[str, ...]
) -> None:
    """Its usage bills at the tier before it, and the later tiers still apply."""
    tiers = price(PricingLoader())[-1].tiers

    loader = PricingLoader()
    node: dict[str, Any] = loader.pricing_data["services"][service]["us-east-1"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = "bad"

    assert price(loader)[-1].tiers == tiers[1:]
    assert loader.fallbacks == [(service, "us-east-1", ".".join(path))]


@pytest.mark.parametrize("rate", [0, -0.01])
def test_a_free_or_negative_transfer_rate_is_not_believed(
    loader: PricingLoader, rate: float
) -> None:
    """Cross-zone traffic is never free, so a zero would silently drop the charge."""
    loader.pricing_data["data_transfer"]["regional_per_gb"] = rate
    assert loader.get_regional_data_transfer_rate("eu-west-1") == 0.01
    assert loader.fallback_count == 1


# --------------------------------------------------------------------------- no false positives


#: One call per meter: every billing mode, tier and add-on that reads its own key.
PRICED_CALLS: dict[str, Callable[[PricingLoader, str], float]] = {
    "ec2": lambda p, r: p.get_hourly_price("ec2", r, "m5.large"),
    "ebs-gp3": lambda p, r: p.get_ebs_hourly_price("gp3", 100, 4000, 200, r),
    "ebs-io1": lambda p, r: p.get_ebs_hourly_price("io1", 100, iops=1000, region=r),
    "rds": lambda p, r: p.get_rds_hourly_price(
        engine="mysql",
        db_instance_class="db.t3.micro",
        allocated_storage=20,
        storage_type="gp2",
        region=r,
    ),
    "rds-io1": lambda p, r: p.get_rds_hourly_price(
        engine="postgres",
        db_instance_class="db.m5.large",
        allocated_storage=100,
        storage_type="io1",
        iops=2000,
        region=r,
    ),
    "s3": lambda p, r: p.get_s3_hourly_price(
        "STANDARD", 100.0, r, put_requests=1000, get_requests=1000, data_transfer_gb=50.0
    ),
    "lambda": lambda p, r: p.get_lambda_hourly_price(128, r),
    "dynamodb-on-demand": lambda p, r: p.get_dynamodb_hourly_price("PAY_PER_REQUEST", region=r),
    "dynamodb-provisioned": lambda p, r: p.get_dynamodb_hourly_price("PROVISIONED", 5, 5, 1.0, r),
    "alb": lambda p, r: p.get_elb_hourly_price("application", r, lcu_hours=10.0),
    "nlb": lambda p, r: p.get_elb_hourly_price("network", r, lcu_hours=10.0),
    "gwlb": lambda p, r: p.get_elb_hourly_price("gateway", r, lcu_hours=10.0),
    "eks": lambda p, r: p.get_eks_cluster_hourly_price(r),
    "eks-nodegroup": lambda p, r: p.get_eks_nodegroup_hourly_price(["t3.medium"], 2, r),
    "fargate": lambda p, r: p.get_ecs_fargate_hourly_price(cpu="256", memory="512", region=r),
    "ecs-service": lambda p, r: p.get_ecs_service_hourly_price("256", "512", 2, "FARGATE", r),
    "opensearch": lambda p, r: p.get_opensearch_hourly_price(
        instance_type="m5.large.search",
        instance_count=2,
        ebs_volume_size=100,
        region=r,
        dedicated_master_enabled=True,
        dedicated_master_type="m5.large.search",
        dedicated_master_count=3,
    ),
    "elasticache": lambda p, r: p.get_elasticache_hourly_price("cache.t3.micro", "redis", 2, r),
    "redshift": lambda p, r: p.get_redshift_hourly_price("ra3.large", 2, r),
    "sqs": lambda p, r: p.get_sqs_hourly_price(False, 1_000_000, r),
    "sqs-fifo": lambda p, r: p.get_sqs_hourly_price(True, 1_000_000, r),
    "sns": lambda p, r: p.get_sns_hourly_price(1_000_000, r),
    "sns-fifo": lambda p, r: p.get_sns_hourly_price(1_000_000, r, fifo_topic=True),
    "natgateway": lambda p, r: p.get_natgateway_hourly_price(100.0, r),
    "public-ipv4": lambda p, r: p.get_public_ipv4_hourly_price("in_use", r),
    "public-ipv4-idle": lambda p, r: p.get_public_ipv4_hourly_price("idle", r),
    "vpc-endpoint": lambda p, r: p.get_vpc_endpoint_hourly_price(2, 100.0, r),
    "transit-gateway": lambda p, r: p.get_transit_gateway_attachment_hourly_price(100.0, r),
    "cloudwatchlogs": lambda p, r: p.get_cloudwatchlogs_hourly_price(100.0, 50.0, r),
    # 20 PB is far past the first tier, so every tier is read.
    "cloudfront": lambda p, r: p.get_cloudfront_hourly_price(1_000_000, 20 * 1024 * 1024, r),
    "kms": lambda p, r: p.get_kms_hourly_price("SYMMETRIC_DEFAULT", 100_000, r),
    "kms-asymmetric": lambda p, r: p.get_kms_hourly_price("RSA_2048", 100_000, r),
    "api-rest": lambda p, r: p.get_apigateway_hourly_price("REST", 1_000_000, r),
    "api-http": lambda p, r: p.get_apigateway_hourly_price("HTTP", 1_000_000, r),
    "api-websocket": lambda p, r: p.get_apigateway_hourly_price("WEBSOCKET", 1_000_000, r),
    "secretsmanager": lambda p, r: p.get_secretsmanager_hourly_price(100_000, r),
    "athena": lambda p, r: p.get_athena_workgroup_hourly_price(10.0, r),
    "athena-capacity": lambda p, r: p.get_athena_capacity_reservation_hourly_price(4, r),
    "glue-job": lambda p, r: p.get_glue_job_hourly_price("STANDARD", 600, r),
    "glue-flex-job": lambda p, r: p.get_glue_job_hourly_price("FLEX", 600, r),
    "glue-crawler": lambda p, r: p.get_glue_crawler_hourly_price(20, r),
    "glue-catalog": lambda p, r: p.get_glue_catalog_hourly_price(1_000_000, 1_000_000, r),
    "cloudwatch-metrics": lambda p, r: sum_line_items(
        p.price_cloudwatch_metrics(100, 1_000_000, 1_000_000, r)
    ),
    "cloudwatch-alarm": lambda p, r: sum_line_items(p.price_cloudwatch_alarm("standard", 1, r)),
    "cloudwatch-alarm-high-resolution": lambda p, r: sum_line_items(
        p.price_cloudwatch_alarm("high_resolution", 1, r)
    ),
    "cloudwatch-alarm-composite": lambda p, r: sum_line_items(
        p.price_cloudwatch_alarm("composite", 1, r)
    ),
    "cloudwatch-dashboard": lambda p, _: sum_line_items(p.price_cloudwatch_dashboard()),
}


def test_every_meter_is_priced_in_us_east_1(loader: PricingLoader) -> None:
    """A miss here is a gap in the artifact or a wrong key in the loader, never noise."""
    for name, price in PRICED_CALLS.items():
        assert price(loader, "us-east-1") > 0, name
        assert loader.fallbacks == [], name


@pytest.mark.parametrize("region", ["us-gov-west-1", "il-central-1", "mx-central-1"])
@pytest.mark.parametrize(
    "service",
    [
        "redshift",
        "sqs",
        "sns",
        "cloudwatchlogs",
        "kms",
        "secretsmanager",
        "athena",
        "glue-job",
        "glue-crawler",
        "glue-catalog",
    ],
)
def test_small_services_are_priced_outside_the_main_regions(
    loader: PricingLoader, service: str, region: str
) -> None:
    PRICED_CALLS[service](loader, region)
    assert loader.fallbacks == []


def test_fifo_topics_read_their_own_rate(loader: PricingLoader) -> None:
    """The fallback tests cannot tell a wrong key from the right one when both exist."""
    rates = loader.pricing_data["services"]["sns"]["us-east-1"]["publish"]
    assert rates["fifo_per_million"] != rates["standard_per_million"]
    price = loader.get_sns_hourly_price(1_000_000, "us-east-1", fifo_topic=True)
    assert price == pytest.approx(rates["fifo_per_million"] / MONTH)


def test_golden_scenario_records_no_fallbacks(tmp_path: Path) -> None:
    """The committed golden output contains no default price."""
    scenario = load_scenario(str(GOLDEN_SCENARIO))
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.add_observer(
        CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    assert director.pricing_loader.fallbacks == []


# --------------------------------------------------------------------------- deliberate gaps


@pytest.mark.parametrize(
    ("price", "expected", "recorded"),
    [
        pytest.param(
            lambda p: p.get_s3_hourly_price("DEEP_ARCHIVE", 1000.0, region="us-east-1"),
            1000 * 0.00099 / MONTH,
            [("s3", "us-east-1", "storage.DEEP_ARCHIVE.per_gb_month")],
            id="s3-deep-archive",
        ),
        pytest.param(
            lambda p: p.get_ecs_fargate_hourly_price(
                cpu="1024", memory="2048", region="us-east-1", spot=True
            ),
            0.012144 + 2 * 0.0013335,
            [
                ("ecs", "us-east-1", "fargate_spot.cpu_per_vcpu_hour"),
                ("ecs", "us-east-1", "fargate_spot.memory_per_gb_hour"),
            ],
            id="fargate-spot",
        ),
        pytest.param(
            lambda p: p.get_sns_hourly_price(1_000_000, "us-gov-east-1", fifo_topic=True),
            0.30 / MONTH,
            [("sns", "us-gov-east-1", "publish.fifo_per_million")],
            id="sns-fifo-in-govcloud",
        ),
    ],
)
def test_keys_the_offers_do_not_publish_use_a_recorded_default(
    loader: PricingLoader,
    price: Callable[[PricingLoader], float],
    expected: float,
    recorded: list[tuple[str, str, str]],
) -> None:
    """``provenance.omitted`` lists these; the defaults are the only source of the price."""
    assert price(loader) == pytest.approx(expected)
    assert loader.fallbacks == recorded


# --------------------------------------------------------------------------- recording


def test_one_missing_key_warns_once_however_it_is_reached(
    loader: PricingLoader, caplog: pytest.LogCaptureFixture
) -> None:
    """Different sizes miss the price cache but share the missing key, also across threads."""
    threads = [
        threading.Thread(
            target=loader.get_ebs_hourly_price, args=("gp3", size, None, None, NOWHERE)
        )
        for size in (100, 100, 100, 200, 300, 400)
    ]
    with caplog.at_level(logging.WARNING):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert loader.fallback_count == 1
    assert caplog.text.count("Pricing fallback:") == 1


def test_each_loader_records_its_own_fallbacks(loader: PricingLoader) -> None:
    """A second run in the process must not inherit the first one's cache and stay silent."""
    other = PricingLoader()
    loader.get_ebs_hourly_price("gp3", 100, region=NOWHERE)
    assert (loader.fallback_count, other.fallback_count) == (1, 0)
    other.get_ebs_hourly_price("gp3", 100, region=NOWHERE)
    assert (loader.fallback_count, other.fallback_count) == (1, 1)
