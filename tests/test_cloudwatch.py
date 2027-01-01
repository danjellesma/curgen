"""CloudWatch custom metrics, alarms, dashboards and API requests.

Every cost here comes from the invented rates in ``priced_run_helpers``, so these tests say how
CloudWatch is metered and billed, not what it costs.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.models import (
    CloudWatchAlarmResource,
    CloudWatchDashboardResource,
    CloudWatchMetricGroupResource,
    ResourceState,
)
from curgen.pricing import PricingLoader
from curgen.scenario import ScriptedEvent, load_scenario
from tests.bill_run_helpers import (
    TEACHING,
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
)
from tests.priced_run_helpers import billed, made_up_cloudwatch_pricing_file, monthly
from tests.service_helpers import ACCOUNT, REGION, ServiceRun, make_director, run_events

SECOND_ACCOUNT = "210987654321"
SPIKE_SCENARIO = TEACHING / "cloudwatch_metric_spike.yaml"


@pytest.fixture(scope="module")
def pricing_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return made_up_cloudwatch_pricing_file(tmp_path_factory.mktemp("pricing"))


@pytest.fixture
def loader(pricing_file: Path) -> PricingLoader:
    return PricingLoader(pricing_file)


# --------------------------------------------------------------------------------- pricing


def test_metric_group_bills_each_meter_it_uses(loader: PricingLoader) -> None:
    items = loader.price_cloudwatch_metrics(300, 2_000_000, 5_000_000)
    assert billed(items) == [
        ("CW:MetricMonitorUsage", "Metrics", monthly(300), Decimal("7.3")),
        ("CW:Requests", "Requests", monthly(2_000_000), Decimal("0.000073")),
        ("CW:GMD-Metrics", "Metrics", monthly(5_000_000), Decimal("0.000146")),
    ]
    assert [item.operation for item in items] == ["MetricStorage", "PutMetricData", "GetMetricData"]
    assert loader.fallbacks == []


def test_unused_meters_have_no_line(loader: PricingLoader) -> None:
    assert loader.price_cloudwatch_metrics(0) == []
    assert [i.usage_type for i in loader.price_cloudwatch_metrics(0, 100)] == ["CW:Requests"]


def test_usage_types_carry_the_region_prefix(loader: PricingLoader) -> None:
    items = [
        *loader.price_cloudwatch_metrics(1, 1, 1, "eu-west-1"),
        *loader.price_cloudwatch_alarm("standard", 1, "eu-west-1"),
    ]
    assert [item.usage_type for item in items] == [
        "EU-CW:MetricMonitorUsage",
        "EU-CW:Requests",
        "EU-CW:GMD-Metrics",
        "EU-CW:AlarmMonitorUsage",
    ]


@pytest.mark.parametrize(
    ("alarm_type", "usage_type", "alarms", "rate"),
    [
        ("standard", "CW:AlarmMonitorUsage", 4, "1.46"),
        ("high_resolution", "CW:HighResAlarmMonitorUsage", 4, "2.92"),
        ("composite", "CW:CompositeAlarmMonitorUsage", 1, "4.38"),
    ],
)
def test_metric_alarms_bill_per_metric_and_composite_alarms_once(
    loader: PricingLoader, alarm_type: str, usage_type: str, alarms: int, rate: str
) -> None:
    items = loader.price_cloudwatch_alarm(alarm_type, 4)
    assert billed(items) == [(usage_type, "Alarms", monthly(alarms), Decimal(rate))]


@pytest.mark.parametrize(
    ("metrics", "usage_type"),
    [
        (0, "DashboardsUsageHour-Basic"),
        (50, "DashboardsUsageHour-Basic"),
        (51, "DashboardsUsageHour"),
    ],
)
def test_dashboards_have_one_price_and_two_usage_types(
    loader: PricingLoader, metrics: int, usage_type: str
) -> None:
    items = loader.price_cloudwatch_dashboard(metrics)
    assert billed(items) == [(usage_type, "Dashboards", monthly(1), Decimal("21.9"))]


def test_missing_prices_are_recorded_and_bill_nothing(pricing_file: Path) -> None:
    """A gap in the price file must fail ``--strict``, never turn into an invented price."""
    loader = PricingLoader(pricing_file)
    del loader.pricing_data["services"]["cloudwatch"]
    del loader.pricing_data["global"]["cloudwatch"]
    items = [
        *loader.price_cloudwatch_metrics(1, 1, 1),
        *(
            i
            for kind in ("standard", "high_resolution", "composite")
            for i in loader.price_cloudwatch_alarm(kind)
        ),
        *loader.price_cloudwatch_dashboard(),
    ]
    assert {item.rate for item in items} == {Decimal(0)}
    assert loader.fallbacks == [
        ("cloudwatch", REGION, "custom_metrics.per_metric_month"),
        ("cloudwatch", REGION, "api_requests.requests_per_thousand"),
        ("cloudwatch", REGION, "api_requests.get_metric_data_per_thousand_metrics"),
        ("cloudwatch", REGION, "alarms.standard_per_month"),
        ("cloudwatch", REGION, "alarms.high_resolution_per_month"),
        ("cloudwatch", REGION, "alarms.composite_per_month"),
        ("global", "*", "cloudwatch.dashboard_per_month"),
    ]


# --------------------------------------------------------------------------------- the bill


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory, pricing_file: Path) -> ServiceRun:
    """One of everything, created in hour 0, changed in hour 3 and deleted in hour 6."""
    tags = {"Team": "shop"}
    return run_events(
        tmp_path_factory.mktemp("cloudwatch"),
        [
            {
                "hour": 0,
                "action": "create_cloudwatch_metrics",
                "metric_namespace": "Shop/Api",
                "metric_count": 100,
                "monthly_requests": 730_000,
                "monthly_metrics_requested": 73_000,
                "tags": tags,
            },
            {
                "hour": 0,
                "action": "create_cloudwatch_alarms",
                "alarm_name": "errors",
                "metric_count": 3,
                "tags": tags,
            },
            {
                "hour": 0,
                "action": "create_cloudwatch_dashboards",
                "dashboard_name": "ops",
                "tags": tags,
            },
            {
                "hour": 3,
                "action": "update_cloudwatch_metrics",
                "selector": "metric_namespace=Shop/Api",
                "metric_count": 300,
            },
            {
                "hour": 3,
                "action": "update_cloudwatch_alarms",
                "selector": "alarm_name=errors",
                "alarm_type": "high_resolution",
            },
            {
                "hour": 3,
                "action": "update_cloudwatch_dashboards",
                "selector": "dashboard_name=ops",
                "metric_count": 50,
            },
            {"hour": 6, "action": "delete_cloudwatch_metrics", "count": 1},
            {"hour": 6, "action": "delete_cloudwatch_alarms", "count": 1},
            {"hour": 6, "action": "delete_cloudwatch_dashboards", "count": 1},
        ],
        hours=9,
        pricing_file=pricing_file,
    )


def _rows(run: ServiceRun, hour: int) -> dict[str, dict[str, Any]]:
    """The hour's CUR rows by usage type."""
    return {
        row["line_item_usage_type"]: row
        for row in run.cur_rows
        if row["line_item_usage_start_date"].hour == hour
    }


def test_bill_focus_and_ground_truth_agree_every_hour(run: ServiceRun) -> None:
    # Metrics 100 x 0.01, requests 1000 x 0.000073, GetMetricData 100 x 0.000146,
    # alarm 3 x 0.002, dashboard 0.03; then 300 metrics and the high-resolution rate.
    before = 1.0 + 0.073 + 0.0146 + 0.006 + 0.03
    after = 3.0 + 0.073 + 0.0146 + 0.012 + 0.03
    cur, focus, truth = run.cost_by_hour(), run.focus_cost_by_hour(), run.checkpoints()
    for hour, expected in {1: before, 2: before, 4: after, 5: after}.items():
        assert cur[hour] == pytest.approx(expected, abs=1e-9)
        assert focus[hour] == pytest.approx(expected, abs=1e-9)
        assert truth[hour] == pytest.approx(expected, abs=1e-9)
    assert max(cur) == max(focus) == 5
    assert truth[7] == 0
    assert run.director.pricing_loader.fallbacks == []


def test_metrics_and_requests_name_no_resource_and_carry_no_tags(run: ServiceRun) -> None:
    rows = _rows(run, 1)
    for usage_type in ("CW:MetricMonitorUsage", "CW:Requests", "CW:GMD-Metrics"):
        row = rows[usage_type]
        assert row["line_item_product_code"] == "AmazonCloudWatch"
        assert not row["line_item_resource_id"]
        assert not row["resource_tags"]
        assert row["product_region_code"] == REGION


def test_alarms_and_dashboards_are_billed_by_arn_with_their_tags(run: ServiceRun) -> None:
    rows = _rows(run, 1)
    alarm, dashboard = rows["CW:AlarmMonitorUsage"], rows["DashboardsUsageHour"]
    assert alarm["line_item_resource_id"] == f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:errors"
    assert dashboard["line_item_resource_id"] == f"arn:aws:cloudwatch::{ACCOUNT}:dashboard/ops"
    for row in (alarm, dashboard):
        assert "shop" in dict(row["resource_tags"]).values()
    assert dashboard["product_region_code"] is None
    assert dashboard["product_location"] == "Any"


def test_focus_leaves_unknown_resources_and_regions_null(run: ServiceRun) -> None:
    rows = [row for row in run.focus_rows if row["ChargePeriodStart"].hour == 1]
    unidentified = [row for row in rows if row["ResourceId"] is None]
    assert len(unidentified) == 3
    for row in unidentified:
        assert row["ResourceName"] is None
        assert row["ResourceType"] is None
        assert row["RegionId"] == REGION
    (dashboard,) = (row for row in rows if "dashboard/" in (row["ResourceId"] or ""))
    assert dashboard["ResourceName"] == "ops"
    assert dashboard["RegionId"] is None
    assert dashboard["RegionName"] is None


def test_updates_change_the_usage_type_from_their_hour(run: ServiceRun) -> None:
    assert {"CW:AlarmMonitorUsage", "DashboardsUsageHour"} <= set(_rows(run, 2))
    after = set(_rows(run, 4))
    assert {"CW:HighResAlarmMonitorUsage", "DashboardsUsageHour-Basic"} <= after
    assert not {"CW:AlarmMonitorUsage", "DashboardsUsageHour"} & after


def test_ground_truth_ties_a_metric_charge_to_its_group(run: ServiceRun) -> None:
    """The bill cannot name the group, so the record says who publishes what, and where."""
    records = [
        record
        for record in run.ground_truth
        if record["event_type"] == "state_change" and record.get("metric_namespace") == "Shop/Api"
    ]
    assert {(r["account_id"], r["region"]) for r in records} == {(ACCOUNT, REGION)}
    assert [r["metric_count"] for r in records if r["cost_delta"]] == [100, 300, 300]
    assert [r["cost_delta"] for r in records if r["cost_delta"]] == pytest.approx(
        [1.0876, 2.0, -3.0876]
    )


# ----------------------------------------------------------------------------- volume tiers


def test_metric_tiers_count_every_account_and_last_until_the_month_ends(
    tmp_path: Path, pricing_file: Path
) -> None:
    """Two accounts that are each below the first tier's size pass it together."""
    config = {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-31T00:00:00Z",
            "duration_hours": 30,
            "accounts": [
                {"id": ACCOUNT, "name": "payer", "regions": [REGION]},
                {"id": SECOND_ACCOUNT, "name": "member", "regions": [REGION]},
            ],
        },
        "demand": {"enabled": False},
        "scripted_events": [
            {
                "hour": 0,
                "action": "create_cloudwatch_metrics",
                "account_id": account,
                "metric_namespace": "Shop/Api",
                # 365,000 metrics are 500 metric-months an hour, so 10 hours of both
                # accounts are the 10,000 of the first tier.
                "metric_count": 365_000,
            }
            for account in (ACCOUNT, SECOND_ACCOUNT)
        ],
    }
    run = run_bill(config, tmp_path, pricing_file=pricing_file)
    assert_outputs_agree(run)
    assert_deltas_add_up(run)

    def rates_in(hour: int) -> set[float]:
        return {
            round(float(row["line_item_unblended_rate"]), 6)
            for row in run.cur
            if run.hour(row["line_item_usage_start_date"]) == hour
        }

    assert rates_in(5) == {7.3}
    assert rates_in(15) == {3.65}
    assert rates_in(23) == {3.65}
    assert rates_in(24) == {7.3}  # 1 February
    accounts = {row["line_item_usage_account_id"] for row in run.cur}
    assert accounts == {ACCOUNT, SECOND_ACCOUNT}


# ------------------------------------------------------------------------ actions and fields


def test_ids_and_defaults(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    group = director.create_cloudwatch_metrics("Shop/Api", ACCOUNT, REGION)
    alarm = director.create_cloudwatch_alarm("errors", ACCOUNT, REGION)
    dashboard = director.create_cloudwatch_dashboard("ops", ACCOUNT)
    resources = director.world.resources
    assert isinstance(resources[group], CloudWatchMetricGroupResource)
    assert isinstance(resources[alarm], CloudWatchAlarmResource)
    assert isinstance(resources[dashboard], CloudWatchDashboardResource)
    assert group == f"cloudwatch-metrics:{REGION}:{ACCOUNT}:Shop/Api"
    assert resources[dashboard].region == ""
    assert resources[alarm].state == ResourceState.CREATING
    director.env.run(until=60)
    assert resources[alarm].state == ResourceState.ACTIVE


@pytest.mark.parametrize("changes", [{"metric_count": 3}, {"alarm_type": "standard"}])
def test_a_composite_alarm_cannot_be_updated(tmp_path: Path, changes: dict[str, Any]) -> None:
    director = make_director(tmp_path)
    alarm = director.create_cloudwatch_alarm("any", ACCOUNT, REGION, alarm_type="composite")
    director.env.run(until=60)
    assert director.update_cloudwatch_alarm(alarm, **changes) is False
    resource = director.world.resources[alarm]
    assert isinstance(resource, CloudWatchAlarmResource)
    assert (resource.alarm_type, resource.metric_count) == ("composite", 1)


@pytest.mark.parametrize(
    ("event", "message"),
    [
        ({"action": "create_cloudwatch_alarms", "metric_count": 0}, "at least 1"),
        ({"action": "update_cloudwatch_alarms", "metric_count": 0}, "at least 1"),
        ({"action": "update_cloudwatch_alarms", "alarm_type": "composite"}, "cannot become"),
        (
            {"action": "create_cloudwatch_alarms", "alarm_type": "composite", "metric_count": 2},
            "does not apply",
        ),
        ({"action": "create_cloudwatch_alarms", "alarm_type": "anomaly"}, "high_resolution"),
        ({"action": "create_cloudwatch_metrics", "metric_count": -1}, "greater than or equal"),
    ],
)
def test_events_aws_could_not_bill_are_rejected(event: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ScriptedEvent.model_validate({"hour": 0, **event})


def test_a_namespace_can_be_published_to_again(tmp_path: Path, pricing_file: Path) -> None:
    create = {"action": "create_cloudwatch_metrics", "metric_namespace": "Shop/Api"}
    run = run_events(
        tmp_path,
        [
            {"hour": 0, **create, "metric_count": 100},
            {"hour": 2, "action": "delete_cloudwatch_metrics", "count": 1},
            {"hour": 4, **create, "metric_count": 200},
        ],
        hours=7,
        pricing_file=pricing_file,
    )
    costs = run.cost_by_hour()
    assert costs[1] == pytest.approx(1.0)
    assert 3 not in costs
    assert costs[5] == pytest.approx(2.0)
    assert run.checkpoints()[5] == pytest.approx(2.0)


# ------------------------------------------------------------------------- teaching scenario


@pytest.fixture(scope="module")
def spike(tmp_path_factory: pytest.TempPathFactory, pricing_file: Path) -> BillRun:
    scenario = load_scenario(str(SPIKE_SCENARIO))
    return run_bill(scenario, tmp_path_factory.mktemp("spike"), pricing_file=pricing_file)


def test_spike_scenario_outputs_agree(spike: BillRun) -> None:
    assert_outputs_agree(spike)
    assert_deltas_add_up(spike)
    assert spike.warnings() == []
    assert spike.director.pricing_loader.fallbacks == []


def _metric_usage(spike: BillRun, hour: int) -> float:
    return sum(
        row["line_item_usage_amount"]
        for row in spike.cur
        if row["line_item_usage_type"] == "CW:MetricMonitorUsage"
        and spike.hour(row["line_item_usage_start_date"]) == hour
    )


def test_spike_lasts_from_the_deploy_to_the_fix(spike: BillRun) -> None:
    quiet, high = (400 + 250 + 1200) / 730, (250_000 + 250 + 1200) / 730
    assert _metric_usage(spike, 125) == pytest.approx(quiet)
    assert _metric_usage(spike, 127) == pytest.approx(high)
    assert _metric_usage(spike, 197) == pytest.approx(high)
    assert _metric_usage(spike, 199) == pytest.approx(quiet)


def test_ground_truth_labels_the_spike(spike: BillRun) -> None:
    (label,) = json.loads((spike.output_dir / "ground_truth" / "anomalies.json").read_text())
    assert label["name"] == "high_cardinality_metric_spike"
    observed = label["observed"]
    assert observed["status"] == "fired"
    assert observed["first_change_at"] == "2026-03-07T06:00:00Z"
    assert observed["product_codes"] == ["AmazonCloudWatch"]
    assert observed["account_ids"] == ["100000000001"]
    # 249,600 more metrics and 28 million more requests a month, at the first tier's rate.
    assert observed["cost_delta_per_hour"] == pytest.approx(2496 + 2.8, abs=0.01)


def test_spike_passes_the_first_tier_for_both_accounts(spike: BillRun) -> None:
    def rates_in(hour: int) -> dict[str, set[float]]:
        found: dict[str, set[float]] = {}
        for row in spike.cur:
            if (
                row["line_item_usage_type"] == "CW:MetricMonitorUsage"
                and spike.hour(row["line_item_usage_start_date"]) == hour
            ):
                found.setdefault(row["line_item_usage_account_id"], set()).add(
                    round(float(row["line_item_unblended_rate"]), 6)
                )
        return found

    assert set(rates_in(130)) == {"100000000001", "100000000002"}
    assert all(rates == {7.3} for rates in rates_in(130).values())
    assert all(rates == {3.65} for rates in rates_in(300).values())


def test_spike_scenario_uses_every_cloudwatch_meter_beside_logs(spike: BillRun) -> None:
    usage_types = {
        row["line_item_usage_type"]
        for row in spike.cur
        if row["line_item_product_code"] == "AmazonCloudWatch"
    }
    assert {
        "CW:MetricMonitorUsage",
        "CW:Requests",
        "CW:GMD-Metrics",
        "CW:AlarmMonitorUsage",
        "CW:HighResAlarmMonitorUsage",
        "CW:CompositeAlarmMonitorUsage",
        "DashboardsUsageHour",
        "DashboardsUsageHour-Basic",
    } <= usage_types
    assert any("DataProcessing-Bytes" in usage_type for usage_type in usage_types)
