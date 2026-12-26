"""Scenario-declared inter-region traffic bills the sending region at AWS's pair rate.

Expected names, rates and descriptions are the published rows of the AWSDataTransfer offer
of 2026-12-10 (version 20261210175402), quoted here so the bundled table is checked against
AWS and not against itself.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.line_item_descriptions import describe_usage
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.usage_types import REGION_PREFIX, inter_region_transfer
from tests.test_ground_truth_reconciliation import _reconciliation_errors

REPO_ROOT = Path(__file__).resolve().parent.parent
VIRGINIA, IRELAND = "111122223333", "444455556666"

_spec = importlib.util.spec_from_file_location(
    "curgen_build_inter_region_rates", REPO_ROOT / "scripts" / "build_inter_region_rates.py"
)
assert _spec is not None and _spec.loader is not None
build_rates: ModuleType = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = build_rates
_spec.loader.exec_module(build_rates)


@pytest.fixture(scope="module")
def loader() -> PricingLoader:
    return PricingLoader()


# --------------------------------------------------------------------------- rates and names


@pytest.mark.pricing_snapshot
@pytest.mark.parametrize(
    ("source", "destination", "rate"),
    [
        ("us-east-1", "us-west-2", 0.02),
        ("us-east-1", "eu-west-1", 0.02),
        # The one pair AWS halves, both ways.
        ("us-east-1", "us-east-2", 0.01),
        ("us-east-2", "us-east-1", 0.01),
        # Rates belong to the source region, so a pair is not symmetric.
        ("sa-east-1", "us-east-1", 0.138),
        ("us-east-1", "sa-east-1", 0.02),
        ("us-east-1", "ap-southeast-7", 0.08),
        ("eu-west-1", "ca-west-1", 0.05),
        ("ca-west-1", "ca-central-1", 0.02),
        ("il-central-1", "ap-southeast-2", 0.15),
        ("me-central-1", "ap-southeast-7", 0.1105),
        ("us-gov-west-1", "us-east-1", 0.03),
    ],
)
def test_rate_is_awss_rate_for_the_pair(
    loader: PricingLoader, source: str, destination: str, rate: float
) -> None:
    before = list(loader.fallbacks)
    assert loader.get_inter_region_data_transfer_rate(source, destination) == rate
    assert loader.fallbacks == before


@pytest.mark.pricing_snapshot
def test_only_the_pairs_aws_does_not_price_fall_back() -> None:
    """They bill the source region's usual rate, and provenance lists the gap."""
    loader = PricingLoader()
    for source in REGION_PREFIX:
        for destination in REGION_PREFIX:
            if source != destination:
                loader.get_inter_region_data_transfer_rate(source, destination)
    unpriced = ("ap-northeast-3", "sa-east-1")
    assert loader.fallbacks == [
        ("data_transfer", "ap-southeast-3", f"data_transfer.inter_region_per_gb.{to}")
        for to in unpriced
    ]
    assert loader.get_inter_region_data_transfer_rate("ap-southeast-3", "sa-east-1") == 0.10
    assert {f"data_transfer.inter_region_per_gb.ap-southeast-3.{to}" for to in unpriced} == {
        path
        for path in loader.pricing_data["provenance"]["omitted"]
        if path.startswith("data_transfer.")
    }


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (None, 0.02),
        ({"default": "bad"}, 0.02),
        ({"default": 0}, 0.02),
        ({"default": 0.05, "exceptions": {"us-east-2": None}}, 0.05),
        ({"default": 0.05, "exceptions": {"us-east-2": -1}}, 0.05),
    ],
)
def test_an_unusable_rate_bills_the_default_and_is_reported(
    block: dict[str, Any] | None, expected: float
) -> None:
    loader = PricingLoader()
    rates = loader.pricing_data["data_transfer"]["inter_region_per_gb"]
    if block is None:
        del rates["us-east-1"]
    else:
        rates["us-east-1"] = block
    assert loader.get_inter_region_data_transfer_rate("us-east-1", "us-east-2") == expected
    assert loader.fallbacks == [
        ("data_transfer", "us-east-1", "data_transfer.inter_region_per_gb.us-east-2")
    ]


def test_a_destination_the_snapshot_does_not_know_falls_back() -> None:
    loader = PricingLoader()
    assert loader.get_inter_region_data_transfer_rate("us-east-1", "xx-new-1") == 0.02
    assert loader.fallback_count == 1


@pytest.mark.parametrize(
    ("region", "other", "outbound", "usage_type", "description"),
    [
        (
            "us-east-1",
            "us-east-2",
            True,
            "USE1-USE2-AWS-Out-Bytes",
            "$0.01 per GB - US East (Northern Virginia) data transfer to US East (Ohio)",
        ),
        (
            "us-east-2",
            "us-east-1",
            False,
            "USE2-USE1-AWS-In-Bytes",
            "$0.00 per GB - US East (Ohio) data transfer from US East (Northern Virginia)",
        ),
        (
            "eu-west-1",
            "us-west-2",
            True,
            "EU-USW2-AWS-Out-Bytes",
            "$0.02 per GB - EU (Ireland) data transfer to US West (Oregon)",
        ),
        (
            "eu-central-1",
            "eu-west-1",
            True,
            "EUC1-EU-AWS-Out-Bytes",
            "$0.02 per GB - EU (Germany) data transfer to EU (Ireland)",
        ),
        (
            "sa-east-1",
            "us-east-1",
            True,
            "SAE1-USE1-AWS-Out-Bytes",
            "$0.138 per GB - South America (Sao Paulo) data transfer to "
            "US East (Northern Virginia)",
        ),
    ],
)
def test_usage_type_and_description_match_the_offer(
    loader: PricingLoader,
    region: str,
    other: str,
    outbound: bool,
    usage_type: str,
    description: str,
) -> None:
    (item,) = loader.price_inter_region_data_transfer(10, region, other, outbound=outbound)
    assert item.usage_type == usage_type
    assert item.operation == ""
    assert (item.unit, item.quantity) == ("GB", Decimal(10))
    assert (
        describe_usage(
            product_code="AmazonEC2",
            usage_type=item.usage_type,
            operation=item.operation,
            pricing_unit=item.unit,
            rate=float(item.rate),
            region=region,
        )
        == description
    )


# --------------------------------------------------------------------------- the scenario block


def _scenario_dict(**flow: Any) -> dict[str, Any]:
    """Two EC2 groups in two single-region accounts, and one flow between them."""
    return {
        "company": "TestCo",
        "seed": 7,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 4,
            "accounts": [
                {"id": VIRGINIA, "name": "Virginia", "regions": ["us-east-1"]},
                {"id": IRELAND, "name": "Ireland", "regions": ["eu-west-1", "eu-west-2"]},
            ],
        },
        "baseline": {
            "resources": [
                {
                    "service": "ec2",
                    "count": 2,
                    "account_id": account,
                    "instance_type": "m5.large",
                    "availability_zone": zone,
                    "tags": {"role": role},
                }
                for account, zone, role in (
                    (VIRGINIA, "us-east-1a", "web"),
                    (IRELAND, "eu-west-1b", "replica"),
                )
            ]
        },
        "traffic": {
            "inter_region": [
                {
                    "name": "replication",
                    "from_region": "us-east-1",
                    "to_region": "eu-west-1",
                    "from_selector": "tag:role=web",
                    "to_selector": "tag:role=replica",
                    "gb_per_hour": 10.0,
                    **flow,
                }
            ]
        },
    }


@pytest.mark.parametrize(
    ("flow", "message"),
    [
        ({"to_region": "us-east-1"}, "both 'us-east-1'.*traffic.inter_az"),
        ({"to_region": "eu-west-9"}, "Unknown region 'eu-west-9'"),
        ({"to_region": "ap-south-1"}, "any account places no resources there"),
        # Declared, but not first: no resource is ever placed in it.
        ({"to_region": "eu-west-2"}, "first region it declares"),
        ({"from_account_id": IRELAND}, f"account {IRELAND} places no resources"),
        ({"to_account_id": "999988887777"}, "not a declared account"),
        ({"account_id": VIRGINIA}, "Extra inputs are not permitted"),
        ({"from_selector": "nonsense=web"}, "Unknown selector key"),
        ({"gb_per_hour": 0}, "greater than 0"),
        ({"start_hour": 4}, "never bill"),
        ({"start_hour": 2, "end_hour": 2}, "end_hour"),
    ],
)
def test_a_flow_that_cannot_bill_is_rejected_at_load(flow: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(_scenario_dict(**flow))


def test_flow_names_are_unique_across_both_kinds() -> None:
    data = _scenario_dict()
    data["traffic"]["inter_az"] = [
        {
            "name": "replication",
            "from_selector": "tag:role=web",
            "to_selector": "tag:role=web",
            "gb_per_hour": 1,
        }
    ]
    with pytest.raises(ValidationError, match="must be unique"):
        ScenarioConfig.model_validate(data)


# --------------------------------------------------------------------------- the outputs


def _run(tmp_path: Path, data: dict[str, Any]) -> tuple[FluxDirector, Path]:
    scenario = ScenarioConfig.model_validate(data)
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    shared = (director.world, director.pricing_loader)
    director.add_observer(CUR2Observer(tmp_path, *shared, director.interval_ledger, scenario))
    director.add_observer(FocusObserver(tmp_path, *shared, director.interval_ledger, scenario))
    director.add_observer(GroundTruthObserver(tmp_path, *shared))
    director.run()
    return director, tmp_path


def _cur_rows(out: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = read_cur2_table(out).to_pylist()
    return [row for row in rows if row["line_item_usage_type"].endswith("-Bytes")]


def _ground_truth(out: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted((out / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]


def test_cur_rows_carry_awss_product_attributes(tmp_path: Path) -> None:
    """Both rows name the billed region first, as the offer's from/to attributes do."""
    _, out = _run(tmp_path, _scenario_dict())
    rows = _cur_rows(out)
    assert len(rows) == 8
    ireland, virginia = ("EU (Ireland)", "eu-west-1"), ("US East (N. Virginia)", "us-east-1")
    for row in rows:
        outbound = row["line_item_resource_id"] == "dt-region-0-out"
        here, there = (virginia, ireland) if outbound else (ireland, virginia)
        assert row["line_item_usage_type"] == inter_region_transfer(
            here[1], there[1], outbound=outbound
        )
        assert row["line_item_product_code"] == "AmazonEC2"
        assert row["product_product_family"] == "Data Transfer"
        assert row["line_item_usage_account_id"] == (VIRGINIA if outbound else IRELAND)
        assert row["product_region_code"] == here[1]
        assert row["product_location"] is None
        assert row["product_location_type"] is None
        assert row["line_item_availability_zone"] == ("us-east-1a" if outbound else "eu-west-1b")
        assert row["line_item_usage_amount"] == 10
        assert row["line_item_unblended_cost"] == pytest.approx(0.2 if outbound else 0)
        for side, (location, code) in (("from", here), ("to", there)):
            assert row[f"product_{side}_location"] == location
            assert row[f"product_{side}_location_type"] == "AWS Region"
            assert row[f"product_{side}_region_code"] == code
        assert dict(row["product"])["transfer_type"] == (
            "InterRegion Outbound" if outbound else "InterRegion Inbound"
        )


def test_cur_focus_and_ground_truth_agree(tmp_path: Path) -> None:
    """GB and dollars by transfer type are the same in all three, under a changing volume."""
    data = _scenario_dict(end_hour=3, pattern={"type": "linear", "growth_rate": 2.0})
    _, out = _run(tmp_path, data)
    # 10, 12 and 14 GB, at $0.02 out and nothing in.
    expected = {"InterRegion Outbound": (36.0, 0.72), "InterRegion Inbound": (36.0, 0.0)}

    def totals(rows: list[tuple[str, float, float]]) -> dict[str, Any]:
        return {
            kind: pytest.approx(
                (sum(r[1] for r in rows if r[0] == kind), sum(r[2] for r in rows if r[0] == kind))
            )
            for kind in {r[0] for r in rows}
        }

    cur = [
        (
            dict(row["product"])["transfer_type"],
            row["line_item_usage_amount"],
            row["line_item_unblended_cost"],
        )
        for row in _cur_rows(out)
    ]
    assert totals(cur) == expected

    focus_rows = [
        row for row in read_focus_table(out).to_pylist() if row["ResourceType"] == "data_transfer"
    ]
    details = [json.loads(row["SkuPriceDetails"]) for row in focus_rows]
    focus = [
        (detail["x_TransferType"], float(row["ConsumedQuantity"]), float(row["BilledCost"]))
        for detail, row in zip(details, focus_rows, strict=True)
    ]
    assert totals(focus) == expected
    assert {row["SkuMeter"] for row in focus_rows} == {"Data Transfer"}
    assert {(d["x_FromRegionCode"], d["x_ToRegionCode"]) for d in details} == {
        ("us-east-1", "eu-west-1"),
        ("eu-west-1", "us-east-1"),
    }
    assert len({row["SkuId"] for row in focus_rows}) == 2

    records = _ground_truth(out)
    assert _reconciliation_errors(records) == []
    flow = [r for r in records if "transfer_type" in r]
    truth: list[tuple[str, float, float]] = []
    running = dict.fromkeys(expected, 0.0)
    for record in flow:
        assert (record["from_region_code"], record["to_region_code"]) == (
            "us-east-1",
            "eu-west-1",
        )
        kind = record["transfer_type"]
        running[kind] += record["cost_delta"]
        # Every hour of this flow changes the volume, so each record covers one hour.
        if record["new_state"] == "active":
            truth.append((kind, record["gb_per_hour"], running[kind]))
    assert totals(truth) == expected
    assert running == pytest.approx(dict.fromkeys(expected, 0.0))


def _products(out: Path) -> set[tuple[str | None, ...]]:
    return {
        tuple(
            row[f"product_{side}_{name}"]
            for side in ("from", "to")
            for name in ("location", "location_type", "region_code")
        )
        for row in _cur_rows(out)
    }


@pytest.mark.parametrize("granularity", ["hourly", "daily"])
def test_a_commitment_does_not_change_transfer_rows(tmp_path: Path, granularity: str) -> None:
    """Commitment runs render through the allocator, which must keep both kinds' endpoints."""
    data = _scenario_dict()
    data["output"] = {"cur": {"granularity": granularity}}
    data["baseline"]["resources"].append(
        {**data["baseline"]["resources"][0], "availability_zone": "us-east-1b", "tags": {"r": "x"}}
    )
    data["traffic"]["inter_az"] = [
        {"from_selector": "tag:role=web", "to_selector": "tag:r=x", "gb_per_hour": 1}
    ]
    _, plain = _run(tmp_path / "plain", data)
    data["commitments"] = [
        {
            "type": "savings_plan",
            "name": "sp",
            "offering_type": "ComputeSavingsPlans",
            "hourly_commitment": "0.05",
            "payment_option": "No Upfront",
            "term": "1yr",
            "owner_account_id": VIRGINIA,
        }
    ]
    _, committed = _run(tmp_path / "committed", data)
    assert len(_products(plain)) == 3
    assert _products(committed) == _products(plain)
    for out in (plain, committed):
        assert sum(row["line_item_unblended_cost"] for row in _cur_rows(out)) == pytest.approx(
            4 * (10 * 0.02 + 2 * 1 * 0.01)
        )


def test_inter_az_records_and_ids_are_untouched_beside_an_inter_region_flow(
    tmp_path: Path,
) -> None:
    data = _scenario_dict()
    data["baseline"]["resources"].append(
        {**data["baseline"]["resources"][0], "availability_zone": "us-east-1b", "tags": {"r": "x"}}
    )
    data["traffic"]["inter_az"] = [
        {"from_selector": "tag:role=web", "to_selector": "tag:r=x", "gb_per_hour": 1}
    ]
    _, out = _run(tmp_path, data)
    assert {row["line_item_resource_id"] for row in _cur_rows(out)} == {
        "dt-0-0-out",
        "dt-0-0-in",
        "dt-region-0-out",
        "dt-region-0-in",
    }
    started = {r["resource_id"]: r for r in _ground_truth(out) if r["event_type"] == "state_change"}
    assert "transfer_type" not in started["dt-0-0-out"]
    assert started["dt-region-0-in"]["transfer_type"] == "InterRegion Inbound"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda groups: groups[0].update(tags={}), "source selector matched no zonal"),
        (lambda groups: groups[1].update(tags={}), "destination selector matched no zonal"),
    ],
)
def test_a_flow_with_an_empty_side_is_skipped_and_reported(
    tmp_path: Path, change: Callable[[list[dict[str, Any]]], None], reason: str
) -> None:
    data = _scenario_dict(start_hour=1)
    change(data["baseline"]["resources"])
    director, out = _run(tmp_path, data)
    assert _cur_rows(out) == []
    (event,) = director.zero_match_events
    assert (event["action"], event["hour"]) == ("inter_region_traffic", 1)
    assert reason in event["reason"]


# --------------------------------------------------------------------------- the rate builder


def _offer(rates: dict[tuple[str, str], str], **overrides: Any) -> dict[str, Any]:
    """An offer file with an outbound and a free inbound row per pair."""
    products: dict[str, Any] = {}
    terms: dict[str, Any] = {}
    for (source, to), rate in rates.items():
        for outbound, price in ((True, rate), (False, "0.0000000000")):
            sku = f"SKU{len(products)}"
            products[sku] = {
                "attributes": {
                    "transferType": f"InterRegion {'Outbound' if outbound else 'Inbound'}",
                    "fromLocationType": "AWS Region",
                    "toLocationType": "AWS Region",
                    "fromRegionCode": source,
                    "toRegionCode": to,
                    "usagetype": inter_region_transfer(source, to, outbound=outbound),
                }
            }
            dimension = {
                "beginRange": "0",
                "endRange": "Inf",
                "unit": "GB",
                "pricePerUnit": {"USD": price},
                **(overrides if outbound else {}),
            }
            terms[sku] = {"t": {"priceDimensions": {"d": dimension}}}
    return {
        "offerCode": "AWSDataTransfer",
        "version": "1",
        "publicationDate": "2026-12-10T00:00:00Z",
        "products": products,
        "terms": {"OnDemand": terms},
    }


ARTIFACT = {
    "version": "2.5.0",
    "services": {"ec2": {"us-east-1": {}, "us-east-2": {}, "eu-west-1": {}}},
    "data_transfer": {"regional_per_gb": 0.01},
    "provenance": {
        "offers": {"AWSDataTransfer": "2026-12-10"},
        "omitted": ["s3.*.storage.DEEP_ARCHIVE.per_gb_month"],
        "derived": [],
        "curation_notes": "Notes.",
    },
}
RATES = {
    ("us-east-1", "us-east-2"): "0.01",
    ("us-east-1", "eu-west-1"): "0.02",
    ("us-east-2", "us-east-1"): "0.02",
    ("us-east-2", "eu-west-1"): "0.02",
    ("eu-west-1", "us-east-1"): "0.05",
}


def test_builder_keeps_one_default_and_the_exceptions() -> None:
    built = build_rates.with_inter_region_rates(ARTIFACT, _offer(RATES))
    assert built["data_transfer"] == {
        "regional_per_gb": 0.01,
        "inter_region_per_gb": {
            "us-east-1": {"default": 0.01, "exceptions": {"eu-west-1": 0.02}},
            "us-east-2": {"default": 0.02},
            "eu-west-1": {"default": 0.05, "unpriced": ["us-east-2"]},
        },
    }
    assert "data_transfer.inter_region_per_gb.eu-west-1.us-east-2" in built["provenance"]["omitted"]
    # Running it again on its own output changes nothing.
    assert build_rates.with_inter_region_rates(built, _offer(RATES)) == built


@pytest.mark.parametrize(
    ("offer", "message"),
    [
        ({**_offer(RATES), "publicationDate": "2026-12-16T00:00:00Z"}, "dated 2026-12-10"),
        (_offer(RATES, endRange="10240"), "untiered USD per GB"),
        (_offer(RATES, pricePerUnit={"CNY": "0.6"}), "untiered USD per GB"),
        (_offer({("us-east-1", "us-east-2"): "0.01"}), "no outbound rates from eu-west-1"),
    ],
)
def test_builder_refuses_an_offer_it_does_not_understand(
    offer: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        build_rates.with_inter_region_rates(ARTIFACT, offer)
