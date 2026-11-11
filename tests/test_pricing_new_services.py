"""Loader coverage for the six services whose prices now come from AWS offers.

The 2026-11 artifact sources Redshift, SQS, SNS, CloudWatch Logs, KMS and
Secrets Manager from their own AWS Price List offers instead of carried-over
hand-written rates. These tests exercise the public pricing API for each one in
a spread of regions the artifact now covers, and assert the loader reaches the
data with no fallback.

They deliberately do not pin all prices: ``docs/reference/pricing.md`` is the
generated price table, and pinning it twice would just create two places to
update. What matters here is that each service *reads* its new keys from a
non-``us-east-1`` region, including GovCloud and the ``il-``/``mx-`` regions the
old scenario validator rejected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from curgen.pricing import PricingLoader

PRICING_PATH = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"

#: Services whose 2026-11 delivery moved from carried-over values to their own
#: AWS offer files.
NEWLY_SOURCED_SERVICES = [
    "redshift",
    "sqs",
    "sns",
    "cloudwatchlogs",
    "kms",
    "secretsmanager",
]

#: One representative region per geography the delivery adds, plus us-east-1.
REGIONS = ["us-east-1", "us-gov-west-1", "il-central-1", "mx-central-1"]


def _price(loader: PricingLoader, service: str, region: str) -> float:
    if service == "redshift":
        return loader.get_redshift_hourly_price(
            node_type="ra3.large", number_of_nodes=1, region=region
        )
    if service == "sqs":
        return loader.get_sqs_hourly_price(
            fifo_queue=False, monthly_requests=1_000_000, region=region
        )
    if service == "sns":
        return loader.get_sns_hourly_price(monthly_notifications=1_000_000, region=region)
    if service == "cloudwatchlogs":
        return loader.get_cloudwatchlogs_hourly_price(
            stored_gb=100.0, ingested_gb_per_month=50.0, region=region
        )
    if service == "kms":
        return loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT", monthly_requests=100_000, region=region
        )
    if service == "secretsmanager":
        return loader.get_secretsmanager_hourly_price(monthly_api_calls=100_000, region=region)
    raise AssertionError(f"no pricing call for {service}")


@pytest.mark.parametrize("service", NEWLY_SOURCED_SERVICES)
@pytest.mark.parametrize("region", REGIONS)
def test_newly_sourced_service_reads_its_offer_without_fallback(service: str, region: str) -> None:
    loader = PricingLoader()
    price = _price(loader, service, region)
    assert price > 0
    assert loader.fallback_count == 0, f"{service}/{region} fell back: {loader.fallbacks}"


def test_every_newly_sourced_service_is_exported_with_dated_offers() -> None:
    data = json.loads(PRICING_PATH.read_text())
    provenance = data["provenance"]
    assert set(NEWLY_SOURCED_SERVICES) <= set(provenance["exported_services"])
    assert provenance["offers"], "provenance.offers is empty"


def test_sns_fifo_reads_the_offer_outside_govcloud() -> None:
    loader = PricingLoader()
    price = loader.get_sns_hourly_price(
        monthly_notifications=1_000_000, region="us-east-1", fifo_topic=True
    )
    assert price == pytest.approx(0.30 / 730)
    assert loader.fallback_count == 0


def test_kms_asymmetric_reads_the_generic_asymmetric_meter() -> None:
    loader = PricingLoader()
    price = loader.get_kms_hourly_price(
        key_spec="RSA_4096", monthly_requests=10_000, region="us-east-1"
    )
    # $1 key-month + $0.15 per 10k asymmetric requests, hourly.
    assert price == pytest.approx(1.15 / 730)
    assert loader.fallback_count == 0
