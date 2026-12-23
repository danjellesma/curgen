"""Scenario-declared inter-AZ traffic is billed as AWS regional data transfer.

A flow selects two zonal groups, splits its one-way GB/hour across the distinct
zone pairs between them, and creates one synthetic billed side per direction in
each pair. AWS charges ``DataTransfer-Regional-Bytes`` at the same per-GB rate
from both ends, so a flow with one source and one destination zone costs
``2 * gb_per_hour * rate`` per hour.

These tests pin the scenario schema, the two-sided CUR/FOCUS rendering, the
per-hour pattern re-pricing, and the diagnostic a same-zone flow produces.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.models import DataTransferResource
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB, PricingLoader
from curgen.scenario import ScenarioConfig
from tests.test_ground_truth_reconciliation import _reconciliation_errors

ACCOUNT_ID = "111122223333"
ACCOUNT_NAME = "Test Account"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
TRANSFER_USAGE = "DataTransfer-Regional-Bytes"


def _scenario_dict(*, duration_hours: int = 4) -> dict[str, Any]:
    """Build a minimal scenario dict with two pinned EC2 groups."""
    return {
        "company": "TestCo",
        "seed": 7,
        "simulation": {
            "start_date": START,
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT_ID, "name": ACCOUNT_NAME, "regions": [REGION]}],
        },
        "baseline": {
            "resources": [
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "availability_zone": f"{REGION}a",
                    "tags": {"role": "web"},
                },
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "availability_zone": f"{REGION}b",
                    "tags": {"role": "db"},
                },
            ]
        },
        "traffic": {
            "inter_az": [
                {
                    "name": "web-to-db",
                    "from_selector": "tag:role=web",
                    "to_selector": "tag:role=db",
                    "gb_per_hour": 10.0,
                }
            ]
        },
    }


def _scenario(*, duration_hours: int = 4) -> ScenarioConfig:
    return ScenarioConfig.model_validate(_scenario_dict(duration_hours=duration_hours))


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    focus: bool = False,
    ground_truth: bool = False,
) -> tuple[FluxDirector, Path]:
    """Run a director with the requested observers."""
    out = tmp_path / ("focus-run" if focus else "cur-run")
    director = FluxDirector(scenario=scenario, output_dir=out)
    if focus:
        director.add_observer(
            FocusObserver(
                out, director.world, director.pricing_loader, director.interval_ledger, scenario
            )
        )
    else:
        director.add_observer(
            CUR2Observer(
                out, director.world, director.pricing_loader, director.interval_ledger, scenario
            )
        )
    if ground_truth:
        director.add_observer(GroundTruthObserver(out, director.world, director.pricing_loader))
    director.run()
    return director, out


def _records(out: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted((out / "ground_truth").glob("*.jsonl")):
        records.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return records


def _transfer_rows(out: Path) -> dict[str, list[Any]]:
    """The run's inter-AZ transfer rows, column by column."""
    columns = [
        "line_item_product_code",
        "line_item_usage_type",
        "line_item_unblended_cost",
        "line_item_usage_amount",
        "line_item_availability_zone",
        "line_item_usage_start_date",
        "line_item_resource_id",
        "product_product_family",
        "product_from_location",
        "product_from_location_type",
        "product_from_region_code",
        "product_to_location",
        "product_to_location_type",
        "product_to_region_code",
    ]
    table = read_cur2_table(out, columns=columns)
    data = {name: table.column(name).to_pylist() for name in columns}
    keep = [
        index for index, usage in enumerate(data["line_item_usage_type"]) if TRANSFER_USAGE in usage
    ]
    return {name: [values[index] for index in keep] for name, values in data.items()}


class TestTrafficScenarioSchema:
    """The ``traffic.inter_az`` block validates at load time."""

    def test_valid_flow_parses(self) -> None:
        """Omitted timing and shape mean a constant flow for the whole run."""
        scenario = _scenario()
        flow = scenario.traffic.inter_az[0]  # type: ignore[union-attr]
        assert flow.name == "web-to-db"
        assert flow.start_hour == 0
        assert flow.end_hour is None
        assert flow.pattern.type == "constant"

    def test_selector_keys_are_validated(self) -> None:
        """An unknown selector key fails with the shared selector validator."""
        data = _scenario_dict()
        data["traffic"]["inter_az"][0]["from_selector"] = "nonsense=web"
        with pytest.raises(ValidationError, match="Unknown selector key"):
            ScenarioConfig.model_validate(data)

    def test_end_hour_must_follow_start_hour(self) -> None:
        """An end at or before the start would bill nothing."""
        data = _scenario_dict()
        data["traffic"]["inter_az"][0].update({"start_hour": 3, "end_hour": 3})
        with pytest.raises(ValidationError, match="end_hour"):
            ScenarioConfig.model_validate(data)

    def test_start_hour_must_be_inside_the_run(self) -> None:
        """A flow starting at or past the duration never bills."""
        data = _scenario_dict(duration_hours=4)
        data["traffic"]["inter_az"][0]["start_hour"] = 4
        with pytest.raises(ValidationError, match="never bill"):
            ScenarioConfig.model_validate(data)

    def test_undeclared_account_is_rejected(self) -> None:
        """An account filter must name a declared account."""
        data = _scenario_dict()
        data["traffic"]["inter_az"][0]["account_id"] = "999988887777"
        with pytest.raises(ValidationError, match="not a declared account"):
            ScenarioConfig.model_validate(data)

    def test_flow_names_must_be_unique(self) -> None:
        """A duplicated name makes diagnostics ambiguous."""
        data = _scenario_dict()
        duplicate = copy.deepcopy(data["traffic"]["inter_az"][0])
        data["traffic"]["inter_az"].append(duplicate)
        with pytest.raises(ValidationError, match="must be unique"):
            ScenarioConfig.model_validate(data)

    def test_pattern_bounds_must_be_ordered(self) -> None:
        """A lower clamp above the upper clamp can never be met."""
        data = _scenario_dict()
        data["traffic"]["inter_az"][0]["pattern"] = {
            "type": "linear",
            "min_gb_per_hour": 20,
            "max_gb_per_hour": 10,
        }
        with pytest.raises(ValidationError, match="min_gb_per_hour"):
            ScenarioConfig.model_validate(data)


class TestConstantFlow:
    """A constant flow bills both directions in their own zones."""

    def test_two_sides_per_zone_pair_and_both_cur_directions(self, tmp_path: Path) -> None:
        """One pair makes two synthetic resources and two rows an hour."""
        scenario = _scenario(duration_hours=3)
        scenario.traffic.inter_az[0].end_hour = 2  # type: ignore[union-attr]
        director, out = _run(tmp_path, scenario)

        synthetic = [
            resource
            for resource in director.world.resources.values()
            if isinstance(resource, DataTransferResource)
        ]
        assert sorted(resource.id for resource in synthetic) == ["dt-0-0-in", "dt-0-0-out"]
        assert {resource.availability_zone for resource in synthetic} == {
            f"{REGION}a",
            f"{REGION}b",
        }
        assert director.total_resources_created == 4  # two EC2 baseline + two sides

        rows = _transfer_rows(out)
        assert all(code == "AmazonEC2" for code in rows["line_item_product_code"])
        assert all(family == "Data Transfer" for family in rows["product_product_family"])
        # Two billed hours (0 and 1), one sender and one receiver each.
        assert len(rows["line_item_resource_id"]) == 4
        by_hour: dict[datetime, list[str]] = {}
        for start, resource_id in zip(
            rows["line_item_usage_start_date"],
            rows["line_item_resource_id"],
            strict=True,
        ):
            by_hour.setdefault(start, []).append(resource_id)
        assert len(by_hour) == 2
        for resource_ids in by_hour.values():
            assert sorted(resource_ids) == ["dt-0-0-in", "dt-0-0-out"]

        rate = PricingLoader().get_regional_data_transfer_rate(REGION)
        assert rate == DEFAULT_REGIONAL_DATA_TRANSFER_PER_GB
        assert sum(rows["line_item_unblended_cost"]) == pytest.approx(2 * 10.0 * rate * 2)
        assert set(rows["line_item_usage_amount"]) == {10.0}

        outbound = [
            index for index, rid in enumerate(rows["line_item_resource_id"]) if rid.endswith("out")
        ]
        inbound = [
            index for index, rid in enumerate(rows["line_item_resource_id"]) if rid.endswith("in")
        ]
        assert {rows["line_item_availability_zone"][index] for index in outbound} == {f"{REGION}a"}
        assert {rows["line_item_availability_zone"][index] for index in inbound} == {f"{REGION}b"}
        for index in outbound + inbound:
            assert rows["product_from_location"][index] == f"{REGION}a"
            assert rows["product_to_location"][index] == f"{REGION}b"
            assert rows["product_from_region_code"][index] == REGION
            assert rows["product_to_region_code"][index] == REGION
            assert rows["product_from_location_type"][index] == "AWS Availability Zone"
            assert rows["product_to_location_type"][index] == "AWS Availability Zone"

    def test_flow_ending_after_the_run_bills_to_the_last_hour(self, tmp_path: Path) -> None:
        """Like a recurring pattern, a flow may run off the end of the simulation."""
        data = _scenario_dict(duration_hours=3)
        data["traffic"]["inter_az"][0].update({"start_hour": 1, "end_hour": 100})
        director, out = _run(tmp_path, ScenarioConfig.model_validate(data))

        hours = [start.hour for start in _transfer_rows(out)["line_item_usage_start_date"]]
        assert sorted(hours) == [1, 1, 2, 2]
        assert director.zero_match_events == []

    def test_gigabytes_are_split_across_zone_pairs(self, tmp_path: Path) -> None:
        """A second destination zone divides the declared traffic, it does not double it."""
        data = _scenario_dict(duration_hours=1)
        data["baseline"]["resources"].append(
            {**data["baseline"]["resources"][1], "availability_zone": f"{REGION}c"}
        )
        _director, out = _run(tmp_path, ScenarioConfig.model_validate(data))

        rows = _transfer_rows(out)
        assert sorted(rows["line_item_resource_id"]) == [
            "dt-0-0-in",
            "dt-0-0-out",
            "dt-0-1-in",
            "dt-0-1-out",
        ]
        assert rows["line_item_usage_amount"] == pytest.approx([5.0] * 4)


class TestPatternFlow:
    """A pattern re-prices every hour and still reconciles in ground truth."""

    def test_hourly_cost_changes_and_deltas_reconcile(self, tmp_path: Path) -> None:
        """Linear growth bills more each hour; deltas integrate to checkpoints."""
        scenario = _scenario(duration_hours=6)
        scenario.traffic.inter_az[0].pattern.type = "linear"  # type: ignore[union-attr]
        scenario.traffic.inter_az[0].pattern.growth_rate = 2.0  # type: ignore[union-attr]
        _director, out = _run(tmp_path, scenario, ground_truth=True)

        rows = _transfer_rows(out)
        cost_by_hour: dict[datetime, float] = {}
        for start, cost in zip(
            rows["line_item_usage_start_date"],
            rows["line_item_unblended_cost"],
            strict=True,
        ):
            cost_by_hour[start] = cost_by_hour.get(start, 0.0) + cost
        ordered = [cost_by_hour[start] for start in sorted(cost_by_hour)]
        assert len(ordered) == 6
        assert all(later > earlier for earlier, later in zip(ordered, ordered[1:], strict=False))

        assert _reconciliation_errors(_records(out)) == []

    def test_pattern_volume_is_clamped(self, tmp_path: Path) -> None:
        """The declared floor and ceiling bound what a growing pattern bills."""
        data = _scenario_dict(duration_hours=5)
        data["traffic"]["inter_az"][0]["pattern"] = {
            "type": "linear",
            "growth_rate": 2.0,
            "min_gb_per_hour": 13,
            "max_gb_per_hour": 15,
        }
        _director, out = _run(tmp_path, ScenarioConfig.model_validate(data))
        amounts = sorted(_transfer_rows(out)["line_item_usage_amount"])
        assert amounts[0] == pytest.approx(13)
        assert amounts[-1] == pytest.approx(15)


def _move_destination_to_another_region(data: dict[str, Any]) -> None:
    """Put the destination group in a second account that lives in us-west-2."""
    data["simulation"]["accounts"].append(
        {"id": "444455556666", "name": "West", "regions": ["us-west-2"]}
    )
    data["baseline"]["resources"][1].update(
        account_id="444455556666", availability_zone="us-west-2a"
    )


class TestSkippedFlow:
    """A flow that cannot cross zones bills nothing and reports why."""

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            pytest.param(
                lambda data: data["baseline"]["resources"][1].update(
                    availability_zone=f"{REGION}a"
                ),
                "same Availability Zone",
                id="same-zone",
            ),
            pytest.param(
                lambda data: data["baseline"]["resources"][0].update(tags={}),
                "source selector matched no",
                id="no-source",
            ),
            pytest.param(
                lambda data: data["baseline"]["resources"][1].update(tags={}),
                "destination selector matched no",
                id="no-destination",
            ),
            pytest.param(
                _move_destination_to_another_region,
                "span multiple regions: us-east-1, us-west-2",
                id="cross-region",
            ),
        ],
    )
    def test_flow_is_skipped_once_with_its_reason(
        self, tmp_path: Path, change: Callable[[dict[str, Any]], object], reason: str
    ) -> None:
        """The skip is reported at the hour the flow should start, not every hour after."""
        data = _scenario_dict(duration_hours=4)
        data["traffic"]["inter_az"][0]["start_hour"] = 1
        change(data)
        director, out = _run(tmp_path, ScenarioConfig.model_validate(data))

        assert _transfer_rows(out)["line_item_resource_id"] == []
        (event,) = director.zero_match_events
        assert (event["action"], event["hour"]) == ("inter_az_traffic", 1)
        assert event["selector"] == "tag:role=web -> tag:role=db"
        assert reason in event["reason"]


class TestFocusTraffic:
    """FOCUS carries the two-sided transfer with its resolved zone."""

    def test_focus_rows_name_ec2_and_the_billed_zone(self, tmp_path: Path) -> None:
        scenario = _scenario(duration_hours=2)
        _director, out = _run(tmp_path, scenario, focus=True)
        table = read_focus_table(out)
        rows = table.to_pydict()
        selected = [
            index
            for index, resource_type in enumerate(rows["ResourceType"])
            if resource_type == "data_transfer"
        ]
        assert len(selected) == 4
        assert {rows["AvailabilityZone"][index] for index in selected} == {
            f"{REGION}a",
            f"{REGION}b",
        }
        assert {rows["ServiceName"][index] for index in selected} == {
            "Amazon Elastic Compute Cloud"
        }
        assert {rows["SkuMeter"][index] for index in selected} == {"Data Transfer"}
        assert {rows["ConsumedUnit"][index] for index in selected} == {"GB"}
