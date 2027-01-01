"""Public IPv4 addresses, interface endpoints and Transit Gateway, from scenario to bill.

Prices here are made up (see ``tests/made_up_vpc_prices.py``), so these tests hold whatever the
bundled artifact says. The teaching scenario at the end runs on the bundled prices.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.models import (
    TransitGatewayAttachmentResource,
    TransitGatewayResource,
    VPCEndpointResource,
)
from curgen.pricing import PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig, load_scenario
from tests.bill_run_helpers import (
    TEACHING,
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    by_hour,
    run_bill,
)
from tests.made_up_vpc_prices import MADE_UP_VPC_RATES, made_up_pricing_file
from tests.priced_run_helpers import billed
from tests.service_helpers import REGION

OWNER, MEMBER = "111122223333", "222233334444"


@pytest.fixture
def prices(tmp_path: Path) -> PricingLoader:
    return PricingLoader(made_up_pricing_file(tmp_path))


def _config(events: list[dict[str, Any]], hours: int = 6, **extra: Any) -> dict[str, Any]:
    """Two accounts in us-east-1 and one in eu-west-1, with demand variation off."""
    accounts = [
        {"id": OWNER, "name": "network", "regions": [REGION]},
        {"id": MEMBER, "name": "member", "regions": [REGION], "payer_account_id": OWNER},
        {
            "id": "333344445555",
            "name": "europe",
            "regions": ["eu-west-1"],
            "payer_account_id": OWNER,
        },
    ]
    return {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": hours,
            "accounts": accounts,
        },
        "demand": {"enabled": False},
        "scripted_events": events,
        **extra,
    }


def _run(tmp_path: Path, events: list[dict[str, Any]], hours: int = 6, **extra: Any) -> BillRun:
    """Run events at the made-up prices and check that all three outputs agree."""
    run = run_bill(
        _config(events, hours, **extra), tmp_path / "out", made_up_pricing_file(tmp_path)
    )
    assert_outputs_agree(run)
    assert_deltas_add_up(run)
    assert run.director.pricing_loader.fallbacks == []
    assert run.director.ignored_fields == []
    return run


def _costs(run: BillRun) -> dict[int, float]:
    return {
        hour: pytest.approx(cost) for hour, cost in by_hour(run, "line_item_unblended_cost").items()
    }


# --- line items ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "usage_type", "operation", "rate"),
    [
        ("in_use", "USE1-PublicIPv4:InUseAddress", "AssociateAddressVPC", "0.03"),
        ("idle", "USE1-PublicIPv4:IdleAddress", "AllocateAddressVPC", "0.07"),
    ],
)
def test_address_usage_type_says_whether_it_is_in_use(
    prices: PricingLoader, status: str, usage_type: str, operation: str, rate: str
) -> None:
    (item,) = prices.price_public_ipv4(status)
    assert billed([item]) == [(usage_type, "Hrs", Decimal(1), Decimal(rate))]
    assert item.operation == operation


def test_endpoint_bills_each_zone_and_its_data(prices: PricingLoader) -> None:
    items = prices.price_vpc_endpoint(availability_zone_count=3, gb_per_hour=12.5)
    assert billed(items) == [
        ("USE1-VpcEndpoint-Hours", "Hrs", Decimal(3), Decimal("0.11")),
        ("USE1-VpcEndpoint-Bytes", "GB", Decimal("12.5"), Decimal("0.05")),
    ]
    assert [(tier.above, tier.rate) for tier in items[1].tiers] == [
        (Decimal(1000), Decimal("0.02")),
        (Decimal(3000), Decimal("0.01")),
    ]


def test_attachment_bills_its_hour_and_its_data(prices: PricingLoader) -> None:
    assert billed(prices.price_transit_gateway_attachment(gb_per_hour=10)) == [
        ("USE1-TransitGateway-Hours", "hour", Decimal(1), Decimal("0.13")),
        ("USE1-TransitGateway-Bytes", "GigaBytes", Decimal(10), Decimal("0.04")),
    ]


def test_usage_types_carry_the_region_prefix(prices: PricingLoader) -> None:
    (item,) = prices.price_public_ipv4("idle", "ap-southeast-2")
    assert item.usage_type == "APS2-PublicIPv4:IdleAddress"


def test_a_missing_price_bills_nothing_and_says_so(prices: PricingLoader) -> None:
    """There is no guessed rate for these: the run reports every price it lacks."""
    region = "xx-nowhere-1"
    items = [
        *prices.price_public_ipv4("in_use", region),
        *prices.price_public_ipv4("idle", region),
        *prices.price_vpc_endpoint(1, 5, region),
        *prices.price_transit_gateway_attachment(5, region),
    ]
    assert sum_line_items(items) == 0
    assert {key for _, _, key in prices.fallbacks} == {
        "public_ipv4.in_use_hourly_price",
        "public_ipv4.idle_hourly_price",
        "interface_endpoint.hourly_price",
        "interface_endpoint.data_processing_per_gb",
        "transit_gateway.attachment_hourly_price",
        "transit_gateway.data_processing_per_gb",
    }


# --- public IPv4 addresses -------------------------------------------------------------


def test_an_address_changes_meter_when_it_becomes_idle(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_public_ipv4_addresses"},
            {"hour": 3, "action": "update_public_ipv4_addresses", "address_status": "idle"},
            {"hour": 5, "action": "delete_public_ipv4_addresses"},
        ],
    )
    assert _costs(run) == {1: 0.03, 2: 0.03, 3: 0.07, 4: 0.07}
    assert len({row["line_item_resource_id"] for row in run.cur}) == 1
    assert [record["address_status"] for record in run.changes()][-3:] == ["idle"] * 3


def test_an_idle_address_in_the_baseline_bills_from_the_first_hour(tmp_path: Path) -> None:
    waste = {"type": "idle_public_ipv4", "count": 2, "account_id": MEMBER, "tags": {"Team": "a"}}
    run = _run(tmp_path, [], hours=2, baseline={"waste": [waste]})
    assert _costs(run) == {0: 0.14, 1: 0.14}
    assert {row["line_item_usage_account_id"] for row in run.cur} == {MEMBER}
    assert {row["line_item_usage_type"] for row in run.cur} == {"USE1-PublicIPv4:IdleAddress"}


def test_nothing_else_creates_an_address(tmp_path: Path) -> None:
    """Existing scenarios keep their bill: an address exists only when it is asked for."""
    config = _config(
        [
            {"hour": 0, "action": "launch_instances", "instance_type": "t3.micro"},
            {"hour": 0, "action": "create_nat_gateways", "connectivity_type": "public"},
            {"hour": 0, "action": "create_load_balancers", "scheme": "internet-facing"},
        ],
        hours=3,
    )
    run = run_bill(config, tmp_path)
    assert "AmazonVPC" not in {row["line_item_product_code"] for row in run.cur}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("address_status", "unused"),
        ("availability_zone_count", 0),
        ("availability_zone_count", 7),
        ("gb_per_hour", -1),
    ],
)
def test_event_fields_are_checked_when_the_scenario_loads(field: str, value: Any) -> None:
    event = {"hour": 0, "action": "create_vpc_endpoints", field: value}
    with pytest.raises(ValidationError, match=field):
        ScenarioConfig.model_validate(_config([event]))


# --- interface endpoints ---------------------------------------------------------------


def test_an_endpoint_reprices_when_its_zones_or_data_change(tmp_path: Path) -> None:
    endpoint = {"availability_zone_count": 2, "gb_per_hour": 10, "endpoint_service": "ecr.dkr"}
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_vpc_endpoints", "vpc_id": "vpc-mine", **endpoint},
            {"hour": 2, "action": "update_vpc_endpoints", "availability_zone_count": 3},
            {"hour": 3, "action": "update_vpc_endpoints", "gb_per_hour": 0},
            {"hour": 4, "action": "delete_vpc_endpoints"},
        ],
    )
    hours_only = 3 * 0.11
    assert _costs(run)[1] == 2 * 0.11 + 10 * 0.05
    assert _costs(run)[2] == hours_only + 10 * 0.05
    assert _costs(run)[3] == hours_only
    assert max(_costs(run)) == 3
    (resource,) = run.director.world.resources.values()
    assert isinstance(resource, VPCEndpointResource)
    assert resource.vpc_id == "vpc-mine"
    assert resource.endpoint_service == "com.amazonaws.us-east-1.ecr.dkr"


def test_a_full_endpoint_service_name_is_kept(tmp_path: Path) -> None:
    name = "com.amazonaws.vpce.us-east-1.vpce-svc-0123456789abcdef0"
    event = {"hour": 0, "action": "create_vpc_endpoints", "endpoint_service": name}
    (resource,) = _run(tmp_path, [event], hours=1).director.world.resources.values()
    assert isinstance(resource, VPCEndpointResource)
    assert resource.endpoint_service == name
    assert re.fullmatch(r"vpc-[0-9a-f]{17}", resource.vpc_id)


def test_endpoint_data_reaches_the_monthly_tiers_across_accounts(tmp_path: Path) -> None:
    """Two accounts' endpoints count towards one tier: 600 GB an hour between them."""
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_vpc_endpoints", "gb_per_hour": 400},
            {
                "hour": 0,
                "action": "create_vpc_endpoints",
                "gb_per_hour": 200,
                "account_id": MEMBER,
            },
        ],
        hours=8,
    )
    fixed = 2 * 0.11
    expected = {
        1: fixed + 600 * 0.05,
        2: fixed + 400 * 0.05 + 200 * 0.02,  # the month reaches 1,000 GB
        3: fixed + 600 * 0.02,
        4: fixed + 600 * 0.02,
        5: fixed + 600 * 0.02,  # exactly 3,000 GB at the end
        6: fixed + 600 * 0.01,
        7: fixed + 600 * 0.01,
    }
    assert _costs(run) == expected
    assert run.changes(cause="usage_tier")


# --- Transit Gateway -------------------------------------------------------------------


def _attach(hour: int, **fields: Any) -> dict[str, Any]:
    return {"hour": hour, "action": "create_transit_gateway_attachments", **fields}


def test_each_account_pays_for_its_own_vpc_on_a_shared_gateway(tmp_path: Path) -> None:
    """https://aws.amazon.com/transit-gateway/pricing/: the VPC's owner pays both meters."""
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "core"},
            _attach(0, transit_gateway_name="core", account_id=MEMBER, gb_per_hour=10),
            _attach(0, transit_gateway_name="core", account_id=MEMBER, gb_per_hour=20),
        ],
        hours=3,
    )
    by_account: defaultdict[str, float] = defaultdict(float)
    for row in run.cur:
        by_account[row["line_item_usage_account_id"]] += row["line_item_unblended_cost"]
    assert by_account == {MEMBER: pytest.approx(2 * (2 * 0.13 + 30 * 0.04))}

    resources = list(run.director.world.resources.values())
    (gateway,) = [r for r in resources if isinstance(r, TransitGatewayResource)]
    attachments = [r for r in resources if isinstance(r, TransitGatewayAttachmentResource)]
    assert gateway.account_id == OWNER
    assert {a.transit_gateway_id for a in attachments} == {gateway.transit_gateway_id}


def test_a_gateway_alone_costs_nothing(tmp_path: Path) -> None:
    run = _run(tmp_path, [{"hour": 0, "action": "create_transit_gateways", "count": 2}], hours=3)
    assert run.cur == []
    assert {record["cost_delta"] for record in run.changes()} == {0.0}


def test_an_attachment_without_a_name_joins_the_first_gateway(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "first"},
            {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "second"},
            _attach(1),
        ],
        hours=2,
    )
    (attachment,) = [
        r
        for r in run.director.world.resources.values()
        if isinstance(r, TransitGatewayAttachmentResource)
    ]
    assert attachment.transit_gateway_name == "first"


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"transit_gateway_name": "typo"}, "no Transit Gateway named 'typo' in us-east-1"),
        # Attachments stay in the gateway's region; the account only has eu-west-1.
        ({"account_id": "333344445555"}, "no Transit Gateway in eu-west-1"),
    ],
    ids=["unknown-name", "other-region"],
)
def test_an_attachment_needs_a_gateway_in_its_region(
    tmp_path: Path, fields: dict[str, Any], reason: str
) -> None:
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "core"},
            _attach(1, **fields),
        ],
        hours=3,
    )
    assert run.cur == []
    assert run.warnings() == [f"{reason}; no VPC was attached"]


def test_a_gateway_is_deleted_after_its_attachments(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_transit_gateways"},
            _attach(0),
            {"hour": 2, "action": "delete_transit_gateways"},
            {"hour": 3, "action": "delete_transit_gateway_attachments"},
            {"hour": 4, "action": "delete_transit_gateways"},
            _attach(5),
        ],
    )
    assert [refusal["hour"] for refusal in run.director.refused_actions] == [2]
    assert {r.state.value for r in run.director.world.resources.values()} == {"terminated"}
    assert run.warnings() == ["no Transit Gateway in us-east-1; no VPC was attached"]
    assert _costs(run) == {1: 0.13, 2: 0.13}


# --- demand and discounts --------------------------------------------------------------


def test_demand_varies_the_data_but_not_the_hours(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            {"hour": 0, "action": "create_transit_gateways"},
            _attach(0, gb_per_hour=100),
            {"hour": 0, "action": "create_vpc_endpoints", "gb_per_hour": 10},
            {"hour": 0, "action": "create_public_ipv4_addresses"},
        ],
        hours=48,
        demand={"enabled": True},
    )
    amounts: defaultdict[str, set[float]] = defaultdict(set)
    for row in run.cur:
        amounts[row["line_item_usage_type"]].add(row["line_item_usage_amount"])
    varied = {usage for usage, values in amounts.items() if len(values) > 1}
    assert varied == {"USE1-TransitGateway-Bytes", "USE1-VpcEndpoint-Bytes"}


# --- the teaching scenario -------------------------------------------------------------


@pytest.fixture(scope="module")
def teaching_run(tmp_path_factory: pytest.TempPathFactory) -> BillRun:
    scenario = load_scenario(str(TEACHING / "vpc_networking.yaml"))
    return run_bill(scenario, tmp_path_factory.mktemp("vpc"))


def test_teaching_scenario_has_every_price_it_needs(teaching_run: BillRun) -> None:
    assert teaching_run.director.pricing_loader.fallbacks == []


def test_teaching_scenario_runs_as_written(teaching_run: BillRun) -> None:
    director = teaching_run.director
    assert_outputs_agree(teaching_run)
    assert_deltas_add_up(teaching_run)
    assert director.zero_match_events == director.refused_actions == []
    assert director.ignored_fields == director.event_warnings == []


def test_teaching_scenario_costs_what_its_comments_say(teaching_run: BillRun) -> None:
    """Each step in the header, in the hour it first bills."""
    cost = by_hour(teaching_run, "line_item_unblended_cost")
    steps = {
        hour: round(cost[hour] - cost[hour - 1], 6)
        for hour in range(1, 72)
        if abs(cost[hour] - cost[hour - 1]) > 1e-9
    }
    assert cost[0] == pytest.approx(0.01)
    assert steps == {1: 1.005, 25: 0.02, 30: 0.9, 48: -0.025, 60: -1.285}


def test_made_up_rates_are_all_different() -> None:
    """A test that read the wrong key would otherwise still pass."""
    flat = [
        rate
        for block in MADE_UP_VPC_RATES.values()
        for value in block.values()
        for rate in (value.values() if isinstance(value, dict) else [value])
    ]
    assert len(flat) == len(set(flat)) == 8
