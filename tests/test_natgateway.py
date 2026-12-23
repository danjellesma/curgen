"""NAT Gateway pricing and the network identity its creation generates."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.models import NATGatewayResource
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import billed, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, make_director


@pytest.mark.parametrize("data_gb", [0, 12.5])
def test_hours_and_processed_gigabytes_bill_separately(tmp_path: Path, data_gb: float) -> None:
    """The gateway always bills its hour; data adds a per-GB line on top."""
    prices = synthetic_pricing(
        tmp_path, "natgateway", {"hourly_price": 0.05, "data_processing_per_gb": 0.04}
    )
    assert billed(prices.price_natgateway(data_processed_gb=data_gb)) == [
        ("NatGateway-Hours", "Hrs", Decimal(1), Decimal("0.05")),
        ("NatGateway-Bytes", "GB", Decimal(str(data_gb)), Decimal("0.04")),
    ]


def test_unpriced_region_falls_back_and_says_so() -> None:
    """A region the snapshot lacks uses the default rates, and the fallback is recorded."""
    prices = PricingLoader()
    hours, data = prices.price_natgateway(data_processed_gb=1, region="xx-nowhere-1")
    assert (hours.rate, data.rate) == (Decimal("0.045"), Decimal("0.045"))
    assert ("natgateway", "xx-nowhere-1", "hourly_price") in prices.fallbacks


@pytest.mark.parametrize(("connectivity", "has_ip"), [("public", True), ("private", False)])
def test_only_public_gateways_get_an_elastic_ip(
    tmp_path: Path, connectivity: str, has_ip: bool
) -> None:
    """Missing network ids are generated; a private gateway has no public address."""
    director = make_director(tmp_path)
    gateway_id = director.create_nat_gateway(
        account_id=ACCOUNT,
        region=REGION,
        connectivity_type=connectivity,  # type: ignore[arg-type]
        subnet_id="subnet-mine",
    )
    gateway = director.world.get_resource(gateway_id)
    assert isinstance(gateway, NATGatewayResource)
    assert gateway.subnet_id == "subnet-mine"
    assert re.fullmatch(r"vpc-[0-9a-f]+", gateway.vpc_id)
    assert (gateway.elastic_ip_allocation_id is not None) is has_ip

    with pytest.raises(ValidationError, match="data_processed_gb"):
        NATGatewayResource.model_validate({**gateway.model_dump(), "data_processed_gb": -1})
