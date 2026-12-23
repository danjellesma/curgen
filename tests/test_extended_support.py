"""RDS and EKS extended support.

Extended support is an explicit billing flag on top of the standard resource
hour: RDS bills a per-vCPU-hour surcharge for a MySQL/PostgreSQL major version
past its end-of-standard-support date, and EKS adds a flat
``AmazonEKS-Hours:extendedSupport`` line to the cluster hour.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.expansion import filter_rds_items_for_state
from curgen.models import RDSResource, RDSState
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import tagged
from tests.service_helpers import ACCOUNT, REGION, ServiceRun, make_director, rates, run_events

HOURS_PER_MONTH = 730


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """A loader over the bundled snapshot."""
    return PricingLoader()


class TestExtendedSupportPricing:
    """Priced line items for the RDS and EKS extended-support surcharges."""

    def test_eks_extended_support_adds_a_surcharge_line(
        self, pricing_loader: PricingLoader
    ) -> None:
        """EKS bills the cluster hour plus a separate extended-support hour."""
        standard = pricing_loader.price_eks_cluster(region="us-east-1")
        assert len(standard) == 1
        assert standard[0].usage_type == "AmazonEKS-Hours:perCluster"
        assert standard[0].rate == Decimal("0.1")
        assert standard[0].quantity == Decimal("1")

        extended = pricing_loader.price_eks_cluster(region="us-east-1", extended_support=True)
        assert len(extended) == 2
        surcharge = extended[1]
        assert surcharge.usage_type == "AmazonEKS-Hours:extendedSupport"
        assert surcharge.rate == Decimal("0.5")
        assert surcharge.quantity == Decimal("1")
        assert surcharge.operation == "ExtendedSupport"
        assert sum((item.cost for item in extended), Decimal("0")) == Decimal("0.60")

    def test_eks_extended_support_uses_the_region_prefix(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Outside us-east-1 both EKS lines carry the ``EU-`` prefix."""
        items = pricing_loader.price_eks_cluster(region="eu-west-1", extended_support=True)
        assert [item.usage_type for item in items] == [
            "EU-AmazonEKS-Hours:perCluster",
            "EU-AmazonEKS-Hours:extendedSupport",
        ]
        assert items[1].rate == Decimal("0.5")

    @pytest.mark.parametrize(
        ("engine", "version", "tier", "multi_az", "region", "usage_type", "vcpus"),
        [
            ("mysql", "5.7", "yr1_yr2", False, "us-east-1", "Yr1-Yr2:MySQL5.7", 2),
            ("postgres", "11", "yr3", True, "us-east-1", "Yr3:PostgreSQL11", 4),
            ("postgres", "11", "yr3", False, "eu-west-1", "Yr3:PostgreSQL11", 2),
        ],
    )
    def test_rds_surcharge_bills_every_vcpu(
        self,
        pricing_loader: PricingLoader,
        engine: str,
        version: str,
        tier: str,
        multi_az: bool,
        region: str,
        usage_type: str,
        vcpus: int,
    ) -> None:
        """db.m5.large has 2 vCPUs; a Multi-AZ standby is charged for its own 2 as well."""
        items = pricing_loader.price_rds(
            engine=engine,
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version=version,
            extended_support=True,
            extended_support_tier=tier,
            multi_az=multi_az,
            region=region,
        )
        (surcharge,) = [item for item in items if "ExtendedSupport" in item.usage_type]
        prefix = "EU-" if region == "eu-west-1" else ""
        assert surcharge.usage_type == f"{prefix}ExtendedSupport:{usage_type}"
        assert (surcharge.quantity, surcharge.unit) == (Decimal(vcpus), "vCPU-Hours")
        # AWS's published rates: year 3 costs more, and eu-west-1 has its own.
        rates = {
            ("yr1_yr2", "us-east-1"): "0.1",
            ("yr3", "us-east-1"): "0.2",
            ("yr3", "eu-west-1"): "0.224",
        }
        assert surcharge.rate == Decimal(rates[tier, region])
        assert pricing_loader.fallbacks == []

    def test_stopped_rds_filters_instance_and_extended_support_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Stopped instances drop instance hours and the regional Extended Support surcharge."""
        items = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="11",
            extended_support=True,
            region="eu-west-1",
        )
        assert any(item.usage_type == "EU-ExtendedSupport:Yr1-Yr2:PostgreSQL11" for item in items)
        kept = filter_rds_items_for_state(items, RDSState.STOPPED)
        assert [item.usage_type for item in kept] == [
            "EU-RDS:GP2-Storage",
            "EU-RDS:ChargedBackupUsage",
        ]
        assert filter_rds_items_for_state(items, "available") == items

    def test_extended_support_is_absent_by_default(self, pricing_loader: PricingLoader) -> None:
        """An old engine version alone does not turn the surcharge on."""
        rds_items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="5.7",
        )
        assert not any("ExtendedSupport" in item.usage_type for item in rds_items)

    def test_get_rds_vcpu_count_reads_the_pricing_artifact(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Known classes read their vCPU count; an unknown class falls back to 2."""
        assert pricing_loader.get_rds_vcpu_count("db.m5.large") == 2
        assert pricing_loader.get_rds_vcpu_count("db.r5.4xlarge") == 16

        assert pricing_loader.get_rds_vcpu_count("db.unknown.class") == 2
        assert any(
            "instance_vcpus.db.unknown.class" in fallback[2]
            for fallback in pricing_loader.fallbacks
        )


def _surcharge_by_hour(run: ServiceRun) -> dict[tuple[str, int], tuple[float, float]]:
    """(usage type, hour) -> (usage amount, unblended cost) of every surcharge row."""
    return {
        (row["line_item_usage_type"], row["line_item_usage_start_date"].hour): (
            row["line_item_usage_amount"],
            round(row["line_item_unblended_cost"], 9),
        )
        for row in run.cur_rows
        if "extendedsupport" in row["line_item_usage_type"].lower()
    }


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """One instance with the surcharge from the start; one of each service gaining it at 3."""
    rds: dict[str, Any] = {
        "action": "create_rds_instances",
        "count": 1,
        "db_instance_class": "db.m5.large",
    }
    events = [
        {
            "hour": 0,
            **rds,
            "engine": "postgres",
            "engine_version": "11",
            "extended_support": True,
            "tags": {"Svc": "from-start"},
        },
        {
            "hour": 0,
            **rds,
            "engine": "mysql",
            "engine_version": "5.7",
            "tags": {"Svc": "changed"},
        },
        {
            "hour": 0,
            "action": "create_eks_clusters",
            "count": 1,
            "cluster_name": "main",
            "tags": {"Svc": "cluster"},
        },
        {
            "hour": 3,
            "action": "update_rds_extended_support",
            "selector": "tag:Svc=changed",
            "extended_support": True,
            "extended_support_tier": "yr3",
        },
        {
            "hour": 3,
            "action": "update_eks_cluster_extended_support",
            "selector": "tag:Svc=cluster",
            "extended_support": True,
        },
    ]
    return run_events(tmp_path_factory.mktemp("extended-support"), events, hours=5)


class TestExtendedSupportOutput:
    """The flag's effect on the bill, from creation and from a mid-run change."""

    def test_surcharge_rows_follow_the_flag(self, run: ServiceRun) -> None:
        """The surcharge starts in the hour the flag is set, at the tier it was set to."""
        expected = {
            ("ExtendedSupport:Yr1-Yr2:PostgreSQL11", hour): (2.0, 0.2) for hour in range(1, 5)
        }
        for hour in (3, 4):
            expected["ExtendedSupport:Yr3:MySQL5.7", hour] = (2.0, 0.4)
            expected["AmazonEKS-Hours:extendedSupport", hour] = (1.0, 0.5)
        assert _surcharge_by_hour(run) == expected

    def test_surcharge_is_additive(self, run: ServiceRun) -> None:
        """The standard instance and cluster hours keep billing beside the surcharge."""
        standard = [
            row["line_item_usage_type"]
            for row in run.cur_rows
            if row["line_item_usage_type"]
            in {"InstanceUsage:db.m5.large", "AmazonEKS-Hours:perCluster"}
        ]
        assert standard.count("InstanceUsage:db.m5.large") == 2 * 4
        assert standard.count("AmazonEKS-Hours:perCluster") == 4

    @pytest.mark.parametrize(("service", "surcharge"), [("changed", 0.4), ("cluster", 0.5)])
    def test_ground_truth_records_the_change(
        self, run: ServiceRun, service: str, surcharge: float
    ) -> None:
        """Turning the flag on is a cost change a detector should find, at its exact size."""
        (resource,) = tagged(run, service)
        deltas = [
            record["cost_delta"]
            for record in run.ground_truth
            if record["event_type"] == "state_change"
            and record["resource_id"] == resource.id
            and "T03:" in record["timestamp"]
        ]
        assert deltas == pytest.approx([surcharge])


def test_stopping_rds_drops_extended_support_surcharge_with_instance_hours(tmp_path: Path) -> None:
    """Extended Support follows instance hours: absent while stopped, in the stop delta."""
    on = {"selector": "tag:Svc=rds"}
    run = run_events(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_rds_instances",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "engine_version": "11",
                "extended_support": True,
                "allocated_storage": 200,
                "storage_type": "gp3",
                "tags": {"Svc": "rds"},
            },
            {"hour": 2, "action": "stop_rds_instances", **on},
        ],
        hours=4,
    )
    (instance,) = tagged(run, "rds")
    region = rates(run.director.pricing_loader, "rds")
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(region["storage"]["gp3_per_gb_month"]) / HOURS_PER_MONTH
    extended_cost = 2.0 * float(region["extended_support"]["postgres_yr1_yr2_per_vcpu_hour"])
    full_cost = instance_cost + storage_cost + extended_cost

    assert run.cost_by_hour() == pytest.approx({1: full_cost, 2: storage_cost, 3: storage_cost})
    usage_by_hour: dict[int, set[str]] = {}
    for row in run.cur_rows:
        if row["line_item_resource_id"] == instance.id:
            usage_by_hour.setdefault(row["line_item_usage_start_date"].hour, set()).add(
                row["line_item_usage_type"]
            )
    assert usage_by_hour == {
        1: {
            "InstanceUsage:db.m5.large",
            "RDS:GP3-Storage",
            "ExtendedSupport:Yr1-Yr2:PostgreSQL11",
        },
        2: {"RDS:GP3-Storage"},
        3: {"RDS:GP3-Storage"},
    }
    assert _surcharge_by_hour(run) == {
        ("ExtendedSupport:Yr1-Yr2:PostgreSQL11", 1): (2.0, round(extended_cost, 9))
    }
    assert run.cost_deltas() == pytest.approx([full_cost, -(instance_cost + extended_cost)])


def test_invalid_updates_are_refused_and_change_nothing(tmp_path: Path) -> None:
    """An unsupported engine, an unknown tier and an empty request are all refusals."""
    director = make_director(tmp_path)
    mariadb, mysql = (
        director.create_rds_instance(
            db_instance_identifier=engine,
            db_instance_class="db.m5.large",
            engine=engine,
            account_id=ACCOUNT,
            region=REGION,
        )
        for engine in ("mariadb", "mysql")
    )
    cluster = director.create_eks_cluster(
        cluster_name="main", kubernetes_version="1.29", account_id=ACCOUNT, region=REGION
    )
    director.env.run(until=1800)

    assert not director.update_rds_extended_support(mariadb, extended_support=True)
    assert not director.update_rds_extended_support(
        mysql, extended_support=True, extended_support_tier="yr4"
    )
    assert not director.update_rds_extended_support(mysql)
    assert not director.update_eks_cluster_extended_support(cluster)
    for arn in (mariadb, mysql):
        instance = director.world.get_resource(arn)
        assert isinstance(instance, RDSResource)
        assert (instance.extended_support, instance.extended_support_tier) == (False, "yr1_yr2")

    # Valid requests succeed, so the refusals above were not about the resource's state.
    assert director.update_rds_extended_support(mysql, extended_support=True)
    assert director.update_eks_cluster_extended_support(cluster, extended_support=True)


@pytest.mark.parametrize("engine", ["mariadb", "oracle-ee", "sqlserver-ee"])
def test_creation_rejects_engines_without_extended_support(tmp_path: Path, engine: str) -> None:
    """Only MySQL and PostgreSQL offer it, so the flag elsewhere is a scenario mistake."""
    with pytest.raises(ValueError, match="only available for the mysql and postgres"):
        make_director(tmp_path).create_rds_instance(
            db_instance_identifier="db",
            db_instance_class="db.m5.large",
            engine=engine,
            account_id=ACCOUNT,
            region=REGION,
            extended_support=True,
        )
