"""Hand-checkable prices and per-resource costs, on top of ``service_helpers``."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from curgen.models import Resource
from curgen.pricing import LineItem, PricingLoader
from tests.service_helpers import REGION, ServiceRun

START = datetime(2024, 1, 15)
BUNDLED_PRICING = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"


def synthetic_pricing(directory: Path, service: str, rates: dict[str, Any]) -> PricingLoader:
    """A loader whose only prices are ``rates``, so expected costs can be worked by hand.

    Tests of how a price is assembled use this rather than the bundled snapshot,
    which changes on every pricing refresh.
    """
    path = directory / "pricing.json"
    path.write_text(json.dumps({"version": "test", "services": {service: {REGION: rates}}}))
    return PricingLoader(path)


def monthly(quantity: float) -> Decimal:
    """A monthly quantity as the hourly share AWS bills: 1/730 of it."""
    return Decimal(str(quantity)) / 730


def billed(items: list[LineItem]) -> list[tuple[str, str, Decimal, Decimal]]:
    """Each line item as (usage type, unit, quantity, rate)."""
    return [(item.usage_type, item.unit, item.quantity, item.rate) for item in items]


def tagged(run: ServiceRun, service: str) -> list[Resource]:
    """Resources a scripted event tagged ``Svc=<service>``, in creation order."""
    return [r for r in run.director.world.resources.values() if r.tags.get("Svc") == service]


def resource_cost_by_hour(run: ServiceRun, resource_id: str) -> dict[int, float]:
    """Unblended cost of one resource per simulated hour, from the CUR rows."""
    totals: defaultdict[int, float] = defaultdict(float)
    for row in run.cur_rows:
        if row["line_item_resource_id"] == resource_id:
            start = row["line_item_usage_start_date"].replace(tzinfo=None)
            totals[int((start - START).total_seconds() // 3600)] += float(
                row["line_item_unblended_cost"]
            )
    return dict(totals)


#: Invented CloudWatch rates, not AWS prices: multiples of 730 hours, so an hourly cost can
#: be worked by hand. Tests of how CloudWatch is billed use these; tests of the bundled
#: pricing snapshot must not.
MADE_UP_CLOUDWATCH_PRICES: dict[str, Any] = {
    "custom_metrics": {
        "per_metric_month": 7.3,
        "per_metric_month_above": {"10000": 3.65, "250000": 1.46, "1000000": 0.73},
    },
    "alarms": {
        "standard_per_month": 1.46,
        "high_resolution_per_month": 2.92,
        "composite_per_month": 4.38,
    },
    "api_requests": {
        "requests_per_thousand": 0.073,
        "get_metric_data_per_thousand_metrics": 0.146,
    },
}
MADE_UP_DASHBOARD_PRICE = 21.9


def made_up_cloudwatch_pricing_file(directory: Path) -> Path:
    """Write the bundled prices with the invented CloudWatch rates in two regions."""
    data = json.loads(BUNDLED_PRICING.read_text())
    data["services"]["cloudwatch"] = dict.fromkeys((REGION, "eu-west-1"), MADE_UP_CLOUDWATCH_PRICES)
    data["global"]["cloudwatch"] = {"dashboard_per_month": MADE_UP_DASHBOARD_PRICE}
    path = directory / "made_up_cloudwatch_pricing.json"
    path.write_text(json.dumps(data))
    return path
