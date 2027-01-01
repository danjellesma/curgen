"""Amazon SageMaker instance hours: endpoints, notebook instances and jobs.

Creation, change and deletion shared with every other service are covered by the tables in
``test_service_billing.py``, ``test_service_lifecycles.py`` and ``test_service_guards.py``.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from curgen.line_item_descriptions import describe_usage
from curgen.models import (
    ResourceState,
    SageMakerEndpointResource,
    SageMakerJobResource,
    SageMakerNotebookResource,
    SageMakerState,
)
from curgen.name_collisions import find_create_name_collisions
from curgen.pricing import DEFAULT_HOURLY_PRICE, PricingLoader
from curgen.scenario import BaselineResource, ScriptedEvent
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    ServiceRun,
    assert_line_items,
    make_director,
    run_events,
)

USES = ("inference", "notebook", "training", "processing", "transform")


def _loader(tmp_path: Path, types: dict[str, dict[str, Any]]) -> PricingLoader:
    """A loader whose only prices are these SageMaker types in us-east-1."""
    path = tmp_path / "pricing.json"
    path.write_text(json.dumps({"services": {"sagemaker": {REGION: types}}}))
    return PricingLoader(path)


def _cost_by_usage_type(run: ServiceRun) -> dict[str, dict[int, float]]:
    """Unblended cost per simulation hour for each usage type."""
    costs: defaultdict[str, dict[int, float]] = defaultdict(dict)
    for row in run.cur_rows:
        hour = row["line_item_usage_start_date"].hour
        hours = costs[row["line_item_usage_type"]]
        hours[hour] = hours.get(hour, 0.0) + float(row["line_item_unblended_cost"])
    return dict(costs)


class TestPricing:
    def test_one_shared_rate_covers_every_use(self, tmp_path: Path) -> None:
        loader = _loader(tmp_path, {"ml.c5.xlarge": {"hourly_price": 0.2}})
        rates = [loader.get_sagemaker_hourly_price("ml.c5.xlarge", use, 3) for use in USES]
        assert rates == pytest.approx([0.6] * 5)
        assert loader.fallbacks == []

    def test_each_use_has_its_own_rate(self, tmp_path: Path) -> None:
        prices = {f"{use}_hourly_price": 1.0 + n for n, use in enumerate(USES)}
        loader = _loader(tmp_path, {"ml.g5.xlarge": prices})
        rates = [loader.get_sagemaker_hourly_price("ml.g5.xlarge", use) for use in USES]
        assert rates == [1.0, 2.0, 3.0, 4.0, 5.0]
        assert loader.fallbacks == []

    def test_a_use_aws_does_not_sell_never_takes_another_uses_rate(self, tmp_path: Path) -> None:
        loader = _loader(tmp_path, {"ml.p5.48xlarge": {"training_hourly_price": 60.0}})
        assert loader.get_sagemaker_hourly_price("ml.p5.48xlarge", "transform") == pytest.approx(
            DEFAULT_HOURLY_PRICE
        )
        assert loader.fallbacks == [("sagemaker", REGION, "ml.p5.48xlarge.transform_hourly_price")]

    def test_an_unbundled_type_and_an_invalid_rate_are_reported(self, tmp_path: Path) -> None:
        loader = _loader(tmp_path, {"ml.m5.large": {"hourly_price": None}})
        for instance_type in ("ml.m5.large", "ml.unknown.large"):
            loader.price_sagemaker(instance_type, "training")
        assert [key for _, _, key in loader.fallbacks] == [
            "ml.m5.large.training_hourly_price",
            "ml.unknown.large.training_hourly_price",
        ]

    def test_line_item_names_the_use_as_aws_does(self, tmp_path: Path) -> None:
        loader = _loader(tmp_path, {"ml.g6.xlarge": {"hourly_price": 1.1267}})
        names = ("Host", "Notebk", "Train", "Processing", "Tsform")
        for use, name in zip(USES, names, strict=True):
            items = loader.price_sagemaker("ml.g6.xlarge", use, 2)
            assert_line_items(items, [(f"USE1-{name}:ml.g6.xlarge", "Hrs", 2, 1.1267)])
            assert items[0].operation == "RunInstance"
            assert items[0].meter == "Compute Usage"
        suffixes = [
            loader.price_sagemaker("ml.g6.xlarge", use)[0].product_attributes["instanceType"]
            for use in USES
        ]
        # AWS spells the training suffix in lower case for this family.
        assert suffixes == [
            "ml.g6.xlarge-Hosting",
            "ml.g6.xlarge-Notebook",
            "ml.g6.xlarge-training",
            "ml.g6.xlarge-Processing",
            "ml.g6.xlarge-BatchTransform",
        ]


@pytest.mark.parametrize(
    ("usage_type", "expected"),
    [
        ("USE1-Host:ml.m5.xlarge", "$0.23 per Hosting ml.m5.xlarge hour in {}"),
        ("USE1-Host:ml.m7i.xlarge", "$0.23 per Hosting hour of ml.m7i.xlarge in {}"),
        ("USE1-Host:ml.t3.medium", "$0.23 per hour for Hosting ml.t3.medium in {}"),
        ("USE1-Host:ml.g4dn.xlarge", "$0.23 for Endpoint ml.g4dn.xlarge"),
        ("USE1-Host:ml.g4dn.2xlarge", "$0.23 per Hosting ml.g4dn.2xlarge hour in {}"),
        ("USE1-Notebk:ml.t3.medium", "$0.23 per Notebook ml.t3.medium hour in {}"),
        ("USE1-Train:ml.m5.xlarge", "$0.23 per Training ml.m5.xlarge hour in {}"),
        ("USE1-Train:ml.p5.48xlarge", "$0.23 per hour for Training ml.p5.48xlarge in {}"),
        ("USE1-Processing:ml.g6.xlarge", "$0.23 per hour for Processing ml.g6.xlarge in {}"),
        ("USE1-Tsform:ml.m5.xlarge", "$0.23 per BatchTransform Job ml.m5.xlarge hour in {}"),
    ],
)
def test_description_follows_aws_wording(usage_type: str, expected: str) -> None:
    description = describe_usage(
        product_code="AmazonSageMaker",
        usage_type=usage_type,
        operation="RunInstance",
        pricing_unit="Hrs",
        rate=0.23,
        region=REGION,
    )
    assert description == expected.format("US East (N. Virginia)")


def test_rows_in_the_bill(tmp_path: Path) -> None:
    """The CUR 2.0 and FOCUS columns that identify a SageMaker charge."""
    event = {
        "hour": 0,
        "action": "create_sagemaker_endpoints",
        "endpoint_name": "rank",
        "instance_type": "ml.m5.xlarge",
        "instance_count": 2,
    }
    run = run_events(tmp_path, [event], hours=2)

    (row,) = run.cur_rows
    arn = f"arn:aws:sagemaker:{REGION}:{ACCOUNT}:endpoint/rank"
    assert {key: row[key] for key in row if key in _CUR_COLUMNS} == {
        "line_item_resource_id": arn,
        "line_item_product_code": "AmazonSageMaker",
        "line_item_usage_type": "USE1-Host:ml.m5.xlarge",
        "line_item_operation": "RunInstance",
        "line_item_usage_amount": 2,
        "line_item_availability_zone": None,
        "product_servicecode": "AmazonSageMaker",
        "product_product_family": "ML Instance",
        "product_instance_type": "ml.m5.xlarge-Hosting",
        "product_instance_family": None,
        "pricing_unit": "Hrs",
    }
    product = dict(row["product"])
    assert product["servicename"] == "Amazon SageMaker"
    assert (product["vcpu"], product["memory"]) == ("4", "16 GiB")

    (charge,) = run.focus_rows
    assert {key: charge[key] for key in _FOCUS_COLUMNS} == {
        "ServiceName": "Amazon SageMaker",
        "ServiceCategory": "AI and Machine Learning",
        "ServiceSubcategory": "Machine Learning",
        "ResourceId": arn,
        "ResourceName": "rank",
        "AvailabilityZone": None,
    }


_CUR_COLUMNS = {
    "line_item_resource_id",
    "line_item_product_code",
    "line_item_usage_type",
    "line_item_operation",
    "line_item_usage_amount",
    "line_item_availability_zone",
    "product_servicecode",
    "product_product_family",
    "product_instance_type",
    "product_instance_family",
    "pricing_unit",
}
_FOCUS_COLUMNS = (
    "ServiceName",
    "ServiceCategory",
    "ServiceSubcategory",
    "ResourceId",
    "ResourceName",
    "AvailabilityZone",
)


class TestJobs:
    @pytest.mark.parametrize(
        ("job_type", "usage"),
        [("training", "Train"), ("processing", "Processing"), ("transform", "Tsform")],
    )
    def test_bills_exactly_its_duration_then_ends(
        self, tmp_path: Path, job_type: str, usage: str
    ) -> None:
        event = {
            "hour": 1,
            "action": "create_sagemaker_jobs",
            "job_type": job_type,
            "instance_type": "ml.m5.xlarge",
            "instance_count": 2,
            "duration_hours": 3,
        }
        run = run_events(tmp_path, [event], hours=8)

        (job,) = run.director.world.resources.values()
        assert isinstance(job, SageMakerJobResource)
        assert job.id.startswith(f"arn:aws:sagemaker:{REGION}:{ACCOUNT}:{job_type}-job/")
        assert job.state is ResourceState.TERMINATED
        assert [step.state for step in job.state_transitions] == [
            SageMakerState.STARTING,
            SageMakerState.IN_PROGRESS,
            SageMakerState.COMPLETED,
        ]
        ran = job.state_transitions[2].timestamp - job.state_transitions[1].timestamp
        assert ran.total_seconds() == 3 * SECONDS_PER_HOUR

        hourly = run.director.pricing_loader.get_sagemaker_hourly_price("ml.m5.xlarge", job_type, 2)
        assert _cost_by_usage_type(run) == {
            f"USE1-{usage}:ml.m5.xlarge": pytest.approx({2: hourly, 3: hourly, 4: hourly})
        }
        assert run.focus_cost_by_hour() == pytest.approx(run.cost_by_hour())
        assert sum(run.cost_deltas()) == pytest.approx(0)
        assert run.checkpoints()[7] == 0

    def test_stopped_early_stays_stopped(self, tmp_path: Path) -> None:
        """The completion timer of a stopped job must not touch it again."""
        events = [
            {"hour": 0, "action": "create_sagemaker_jobs", "duration_hours": 5},
            {"hour": 3, "action": "stop_sagemaker_jobs"},
        ]
        run = run_events(tmp_path, events, hours=8)
        (job,) = run.director.world.resources.values()
        assert isinstance(job, SageMakerJobResource)
        assert job.sagemaker_state is SageMakerState.STOPPED
        assert job.state is ResourceState.TERMINATED
        assert set(run.cost_by_hour()) == {1, 2}

    def test_a_name_can_be_scheduled_again_and_again(self, tmp_path: Path) -> None:
        """AWS never frees a job name, so each run of a repeating job gets its own."""
        events = [
            {
                "hour": hour,
                "action": "create_sagemaker_jobs",
                "job_name": "nightly",
                "duration_hours": 1,
            }
            for hour in (0, 1, 2)
        ]
        director = make_director(tmp_path, events, hours=5)
        director.run()
        names = [
            job.job_name
            for job in director.world.resources.values()
            if isinstance(job, SageMakerJobResource)
        ]
        assert len(set(names)) == 3
        assert all(name.startswith("nightly-") for name in names)

    def test_needs_a_duration(self) -> None:
        with pytest.raises(ValueError, match="requires duration_hours"):
            ScriptedEvent(hour=0, action="create_sagemaker_jobs")

    def test_cannot_be_a_baseline_resource(self) -> None:
        with pytest.raises(ValueError, match="ends on its own"):
            BaselineResource(service="sagemaker_job")


class TestNotebooks:
    def test_resize_needs_a_stop_and_reprices_on_restart(self, tmp_path: Path) -> None:
        name = {"selector": "notebook_name=lab"}
        resize = {"action": "update_sagemaker_notebooks", "instance_type": "ml.m5.xlarge", **name}
        events = [
            {"hour": 0, "action": "create_sagemaker_notebooks", "notebook_name": "lab"},
            {"hour": 2, **resize},
            {"hour": 3, "action": "stop_sagemaker_notebooks", **name},
            {"hour": 4, **resize},
            {"hour": 5, "action": "start_sagemaker_notebooks", **name},
        ]
        run = run_events(tmp_path, events, hours=8)

        assert [(r["hour"], r["action"]) for r in run.director.refused_actions] == [
            (2, "update_sagemaker_notebooks")
        ]
        prices = run.director.pricing_loader
        small = prices.get_sagemaker_hourly_price("ml.t3.medium", "notebook")
        large = prices.get_sagemaker_hourly_price("ml.m5.xlarge", "notebook")
        assert run.cost_by_hour() == pytest.approx({1: small, 2: small, 6: large, 7: large})
        assert run.focus_cost_by_hour() == pytest.approx(run.cost_by_hour())

    def test_delete_is_refused_while_running(self, tmp_path: Path) -> None:
        director = make_director(tmp_path)
        notebook = director.create_sagemaker_notebook("lab", ACCOUNT, REGION)
        director.env.run(until=SECONDS_PER_HOUR)
        assert director.delete_sagemaker_notebook(notebook) is False
        assert director.stop_sagemaker_notebook(notebook) is True
        director.env.run(until=2 * SECONDS_PER_HOUR)
        assert director.delete_sagemaker_notebook(notebook) is True

    def test_a_fixed_name_cannot_be_created_twice(self, tmp_path: Path) -> None:
        create = {"action": "create_sagemaker_notebooks", "notebook_name": "lab"}
        director = make_director(tmp_path, [{"hour": 0, **create}, {"hour": 2, **create}])
        (error,) = find_create_name_collisions(director.scenario)
        assert "notebook-instance/lab" in error


class TestBaselineAndWaste:
    def test_baseline_resources_bill_from_hour_zero(self, tmp_path: Path) -> None:
        run = run_events(
            tmp_path,
            [],
            hours=3,
            baseline=[
                {
                    "service": "sagemaker_endpoint",
                    "instance_type": "ml.m5.xlarge",
                    "instance_count": 2,
                },
                {"service": "sagemaker_notebook", "count": 2},
                {"service": "sagemaker_notebook", "state": "stopped"},
            ],
        )
        prices = run.director.pricing_loader
        endpoint = prices.get_sagemaker_hourly_price("ml.m5.xlarge", "inference", 2)
        notebook = prices.get_sagemaker_hourly_price("ml.t3.medium", "notebook")
        assert _cost_by_usage_type(run) == {
            "USE1-Host:ml.m5.xlarge": pytest.approx(dict.fromkeys(range(3), endpoint)),
            "USE1-Notebk:ml.t3.medium": pytest.approx(dict.fromkeys(range(3), 2 * notebook)),
        }

    def test_waste_types_create_running_resources(self, tmp_path: Path) -> None:
        run = run_events(
            tmp_path,
            [],
            hours=3,
            waste=[
                {"type": "idle_sagemaker_endpoint", "instance_type": "ml.g5.xlarge"},
                {"type": "forgotten_sagemaker_notebook", "age_days": 90},
            ],
        )
        endpoint, notebook = run.director.world.resources.values()
        assert isinstance(endpoint, SageMakerEndpointResource)
        assert isinstance(notebook, SageMakerNotebookResource)
        assert endpoint.instance_type == "ml.g5.xlarge"
        start = run.director.scenario.simulation.start_date
        assert (start - notebook.created_at).days == 90
        assert {key: set(hours) for key, hours in _cost_by_usage_type(run).items()} == {
            "USE1-Host:ml.g5.xlarge": {0, 1, 2},
            "USE1-Notebk:ml.t3.medium": {0, 1, 2},
        }

    def test_a_stopped_baseline_notebook_can_be_started(self, tmp_path: Path) -> None:
        run = run_events(
            tmp_path,
            [{"hour": 1, "action": "start_sagemaker_notebooks"}],
            hours=4,
            baseline=[{"service": "sagemaker_notebook", "state": "stopped"}],
        )
        assert set(run.cost_by_hour()) == {2, 3}
