"""EC2 Spot list price in FOCUS: public On-Demand on every render path.

FOCUS ``ListUnitPrice`` and ``ListCost`` use the public On-Demand rate on EC2
Spot rows, matching CUR 2.0's ``pricing_public_on_demand_rate`` and
``pricing_public_on_demand_cost``. Contracted, billed and effective amounts stay
at the Spot rate (net of a declared discount), ``SkuPriceId`` keeps hashing the
Spot rate, and both FOCUS render paths -- the plain on-demand path and the
commitment-aware path -- agree on hourly and daily rows in v1.4 and v1.5.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver, _stable_sku_price_id
from curgen.scenario import ScenarioConfig
from curgen.spot import SpotConfig

ACCOUNT = "123456789012"
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"
ON_DEMAND_RATE = Decimal("0.096")
TOLERANCE = Decimal("0.000001")
VERSIONS = ("1.4", "1.5")


@dataclass(frozen=True)
class _Run:
    cur_rows: list[dict[str, Any]]
    focus_by_version: dict[str, list[dict[str, Any]]]


def _scenario(*, commitments: bool, discount: bool) -> ScenarioConfig:
    raw: dict[str, Any] = {
        "scenario_name": "focus-spot-list-price",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "spot": {"discount_percent": 65, "instance_types": {INSTANCE_TYPE: 70}},
        "baseline": {
            "resources": [
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": INSTANCE_TYPE,
                    "purchase_option": "spot",
                },
                {"service": "ec2", "count": 1, "instance_type": INSTANCE_TYPE},
            ]
        },
        "scripted_events": [],
    }
    if commitments:
        raw["commitments"] = [
            {
                "type": "savings_plan",
                "name": "spot-list-sp",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.2",
                "term": "1yr",
                "payment_option": "No Upfront",
                "owner_account_id": ACCOUNT,
                "discount_rate": "0.2",
            }
        ]
    if discount:
        raw["discount"] = {"type": "edp", "percent": 10, "services": {"ec2": 20}}
    return ScenarioConfig.model_validate(raw)


def _run(
    tmp_path: Path,
    *,
    commitments: bool,
    discount: bool,
    granularity: str,
) -> _Run:
    scenario = _scenario(commitments=commitments, discount=discount)
    out = tmp_path / f"commit={commitments}-discount={discount}-{granularity}"
    out.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        FocusObserver(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            versions=VERSIONS,
            granularity=granularity,
        )
    )
    director.run()
    cur_rows = read_cur2_table(out).to_pylist()
    focus_by_version = {
        version: read_focus_table(out, version=version).to_pylist() for version in VERSIONS
    }
    return _Run(cur_rows=cur_rows, focus_by_version=focus_by_version)


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def _spot_rate(day: date) -> Decimal:
    config = SpotConfig(discount_percent=65, instance_types={INSTANCE_TYPE: 70})
    return (ON_DEMAND_RATE * config.price_multiplier(42, REGION, INSTANCE_TYPE, day)).quantize(
        Decimal("0.0000000001")
    )


def _day(value: datetime) -> date:
    return value.replace(tzinfo=UTC).date() if value.tzinfo else value.date()


@pytest.mark.parametrize("commitments", [False, True], ids=["plain", "commitment"])
@pytest.mark.parametrize("discount", [False, True], ids=["no-discount", "edp"])
@pytest.mark.parametrize("granularity", ["hourly", "daily"])
def test_spot_list_price_reconciles_and_keeps_sku_price_id(
    tmp_path: Path, commitments: bool, discount: bool, granularity: str
) -> None:
    run = _run(
        tmp_path,
        commitments=commitments,
        discount=discount,
        granularity=granularity,
    )
    cur_billed = sum((_decimal(row["line_item_unblended_cost"]) for row in run.cur_rows), Decimal())
    cur_list = sum(
        (_decimal(row["pricing_public_on_demand_cost"]) for row in run.cur_rows), Decimal()
    )
    discount_fraction = Decimal("0.2") if discount else Decimal(0)

    for version, focus_rows in run.focus_by_version.items():
        # Both cost bases agree with CUR 2.0 over the billing period.
        focus_billed = sum((_decimal(row["BilledCost"]) for row in focus_rows), Decimal())
        focus_list = sum((_decimal(row["ListCost"]) for row in focus_rows), Decimal())
        assert abs(focus_billed - cur_billed) < TOLERANCE, (version, focus_billed, cur_billed)
        assert abs(focus_list - cur_list) < TOLERANCE, (version, focus_list, cur_list)

        spot_rows = [
            row
            for row in focus_rows
            if json.loads(str(row["SkuPriceDetails"])).get("x_Spot") == "True"
        ]
        assert spot_rows, version
        for row in spot_rows:
            day = _day(row["ChargePeriodStart"])
            spot_rate = _spot_rate(day)
            net_spot_rate = (spot_rate * (1 - discount_fraction)).quantize(Decimal("0.0000000001"))
            quantity = _decimal(row["PricingQuantity"])

            assert row["PricingCategory"] == "Dynamic"
            assert _decimal(row["ListUnitPrice"]) == ON_DEMAND_RATE
            assert _decimal(row["PricingCurrencyListUnitPrice"]) == ON_DEMAND_RATE
            assert _decimal(row["ListCost"]) == quantity * ON_DEMAND_RATE
            assert _decimal(row["ContractedUnitPrice"]) == net_spot_rate
            assert _decimal(row["PricingCurrencyContractedUnitPrice"]) == net_spot_rate
            assert _decimal(row["ContractedCost"]) == quantity * net_spot_rate
            assert _decimal(row["BilledCost"]) == quantity * net_spot_rate
            assert _decimal(row["EffectiveCost"]) == quantity * net_spot_rate
            # SkuPriceId hashes the actual line-item rate (the Spot rate, and the
            # same float-rounded Decimal the commitment path read before this
            # change), never the list rate.
            sku_rate = Decimal(str(float(spot_rate))) if commitments else spot_rate
            assert row["SkuPriceId"] == _stable_sku_price_id(
                row["SkuId"], REGION, row["PricingUnit"], sku_rate
            )
