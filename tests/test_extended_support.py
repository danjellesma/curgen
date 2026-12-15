"""Tests for RDS and EKS extended support.

Extended support is an explicit billing flag on top of the standard resource
hour: RDS bills a per-vCPU-hour surcharge for a MySQL/PostgreSQL major version
past its end-of-standard-support date, and EKS adds a flat
``AmazonEKS-Hours:extendedSupport`` line to the cluster hour. These tests cover
the priced line items, the billing keys that split intervals when the flag
flips, the director actions, ground truth, and the end-to-end CUR 2.0 rows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest
from pydantic import ValidationError

from curgen.billing_interval import extract_billing_key, is_billable
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    EKSClusterResource,
    EKSClusterState,
    RDSResource,
    RDSState,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.world import WorldState

ACCOUNT_ID = "123456789012"
REGION = "us-east-1"
START_DATE = datetime(2024, 1, 15, tzinfo=UTC)


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader with default data."""
    return PricingLoader()


@pytest.fixture
def world_state() -> WorldState:
    """Create a fresh world state for testing."""
    return WorldState(seed=42)


@pytest.fixture
def sample_scenario() -> ScenarioConfig:
    """Create a sample scenario configuration."""
    scenario_data = {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 24,
            "accounts": [
                {
                    "id": ACCOUNT_ID,
                    "name": "test-account",
                    "regions": [REGION],
                }
            ],
        },
        "scripted_events": [],
    }
    return ScenarioConfig.model_validate(scenario_data)


@pytest.fixture
def director(sample_scenario: ScenarioConfig, tmp_path: Path) -> FluxDirector:
    """Create a FluxDirector instance."""
    return FluxDirector(
        scenario=sample_scenario,
        output_dir=tmp_path,
    )


def make_rds(
    resource_id: str,
    *,
    engine: str = "postgres",
    engine_version: str = "11",
    extended_support: bool = False,
    extended_support_tier: Literal["yr1_yr2", "yr3"] = "yr1_yr2",
    multi_az: bool = False,
    region: str = REGION,
) -> RDSResource:
    """Build an AVAILABLE RDS instance for billing-key and cost tests."""
    return RDSResource(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=region,
        state=ResourceState.ACTIVE,
        created_at=START_DATE,
        db_instance_identifier=resource_id.rsplit(":", 1)[-1],
        db_instance_arn=resource_id,
        db_instance_class="db.m5.large",
        engine=engine,
        engine_version=engine_version,
        allocated_storage=20,
        storage_type="gp2",
        multi_az=multi_az,
        extended_support=extended_support,
        extended_support_tier=extended_support_tier,
        rds_state=RDSState.AVAILABLE,
    )


def make_eks(
    resource_id: str,
    *,
    extended_support: bool = False,
    region: str = REGION,
) -> EKSClusterResource:
    """Build an ACTIVE EKS cluster for billing-key and cost tests."""
    return EKSClusterResource(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=region,
        state=ResourceState.ACTIVE,
        created_at=START_DATE,
        cluster_name=resource_id.rsplit("/", 1)[-1],
        cluster_arn=resource_id,
        kubernetes_version="1.29",
        endpoint="https://example.gr7.us-east-1.eks.amazonaws.com",
        role_arn="arn:aws:iam::123456789012:role/eks-cluster-role",
        eks_state=EKSClusterState.ACTIVE,
        extended_support=extended_support,
    )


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

    def test_rds_mysql_year_1_and_2_surcharge(self, pricing_loader: PricingLoader) -> None:
        """MySQL 5.7 bills 2 vCPU-hours at $0.10 in us-east-1."""
        items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="5.7",
            extended_support=True,
        )
        assert len(items) == 4
        surcharge = [item for item in items if "ExtendedSupport" in item.usage_type]
        assert len(surcharge) == 1
        item = surcharge[0]
        assert item.usage_type == "ExtendedSupport:Yr1-Yr2:MySQL5.7"
        assert item.quantity == Decimal("2")
        assert item.rate == Decimal("0.1")
        assert item.cost == Decimal("0.2")
        assert item.unit == "vCPU-Hours"
        assert item.operation == "CreateDBInstance"

    def test_rds_postgres_year_3_multi_az_bills_the_standby(
        self, pricing_loader: PricingLoader
    ) -> None:
        """A Multi-AZ PostgreSQL instance bills 2 vCPUs for itself and 2 for the standby."""
        items = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="11",
            extended_support=True,
            extended_support_tier="yr3",
            multi_az=True,
        )
        surcharge = [item for item in items if "ExtendedSupport" in item.usage_type]
        assert len(surcharge) == 1
        item = surcharge[0]
        assert item.usage_type == "ExtendedSupport:Yr3:PostgreSQL11"
        assert item.quantity == Decimal("4")
        assert item.rate == Decimal("0.2")
        assert item.cost == Decimal("0.8")

    def test_rds_extended_support_uses_the_regional_rate(
        self, pricing_loader: PricingLoader
    ) -> None:
        """eu-west-1 PostgreSQL Year 3 prices from its own regional rate."""
        items = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="11",
            region="eu-west-1",
            extended_support=True,
            extended_support_tier="yr3",
        )
        surcharge = [item for item in items if "ExtendedSupport" in item.usage_type]
        assert len(surcharge) == 1
        assert surcharge[0].usage_type == "EU-ExtendedSupport:Yr3:PostgreSQL11"
        assert surcharge[0].rate == Decimal("0.224")
        assert surcharge[0].cost == Decimal("0.448")
        assert pricing_loader.fallbacks == []

    def test_extended_support_is_absent_by_default(self, pricing_loader: PricingLoader) -> None:
        """Neither service emits a surcharge line unless the flag is set."""
        rds_items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=20,
            storage_type="gp2",
            engine_version="5.7",
        )
        assert not any("ExtendedSupport" in item.usage_type for item in rds_items)

        eks_items = pricing_loader.price_eks_cluster(region="us-east-1")
        assert not any("ExtendedSupport" in item.usage_type for item in eks_items)
        assert len(eks_items) == 1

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

    @pytest.mark.parametrize("engine", ["mariadb", "oracle-ee"])
    def test_extended_support_rejects_engines_without_it(self, engine: str) -> None:
        """Only MySQL and PostgreSQL offer RDS Extended Support."""
        with pytest.raises(ValidationError):
            make_rds(
                f"arn:aws:rds:us-east-1:{ACCOUNT_ID}:db:bad-engine",
                engine=engine,
                extended_support=True,
            )


class TestExtendedSupportBillingKeys:
    """The flag must split billing intervals when it flips."""

    def test_rds_key_carries_the_extended_support_flags(self) -> None:
        standard = make_rds(f"arn:aws:rds:us-east-1:{ACCOUNT_ID}:db:standard")
        extended = make_rds(
            f"arn:aws:rds:us-east-1:{ACCOUNT_ID}:db:extended",
            extended_support=True,
            extended_support_tier="yr3",
        )

        standard_key = extract_billing_key(standard)
        extended_key = extract_billing_key(extended)
        assert standard_key != extended_key
        assert standard_key[-3:] == ("11", False, "yr1_yr2")
        assert extended_key[-3:] == ("11", True, "yr3")
        assert is_billable(resource=standard)
        assert is_billable(resource=extended)

    def test_eks_key_carries_the_extended_support_flag(self) -> None:
        standard = make_eks(f"arn:aws:eks:us-east-1:{ACCOUNT_ID}:cluster/standard")
        extended = make_eks(
            f"arn:aws:eks:us-east-1:{ACCOUNT_ID}:cluster/extended",
            extended_support=True,
        )

        standard_key = extract_billing_key(standard)
        extended_key = extract_billing_key(extended)
        assert standard_key != extended_key
        assert standard_key[-1] is False
        assert extended_key[-1] is True
        assert is_billable(resource=standard)
        assert is_billable(resource=extended)


class TestExtendedSupportDirector:
    """Create/update actions keep billing but change the surcharge."""

    def test_update_rds_extended_support_splits_the_interval(self, director: FluxDirector) -> None:
        start = director.scenario.simulation.start_date
        instance_arn = director.create_rds_instance(
            db_instance_identifier="extended-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id=ACCOUNT_ID,
            region=REGION,
        )
        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)

        # Baseline-style forced availability: the ledger opens at the start date.
        resource.rds_state = RDSState.AVAILABLE
        director.world.update_resource_state(instance_arn, ResourceState.ACTIVE, start)
        director._record_billing_change(resource, start)

        director.env.run(until=2 * 3600)
        update_time = director._get_simulation_time()

        assert (
            director.update_rds_extended_support(
                instance_arn, extended_support=True, extended_support_tier="yr3"
            )
            is True
        )
        assert resource.extended_support is True
        assert resource.extended_support_tier == "yr3"

        closed = director.interval_ledger.get_intervals(instance_arn)
        assert closed[-1].end_time == update_time
        assert closed[-1].key[-3:] == ("8.0", False, "yr1_yr2")
        assert director.interval_ledger.active_intervals[instance_arn].key[-3:] == (
            "8.0",
            True,
            "yr3",
        )

        director.interval_ledger.close_all(update_time + timedelta(hours=1))
        post_update = [
            interval
            for interval in director.interval_ledger.get_intervals(instance_arn)
            if interval.start_time == update_time
        ]
        assert len(post_update) == 1
        assert post_update[0].key[-3:] == ("8.0", True, "yr3")
        assert post_update[0].is_billable is True

    def test_update_eks_cluster_extended_support_splits_the_interval(
        self, director: FluxDirector
    ) -> None:
        start = director.scenario.simulation.start_date
        cluster_arn = director.create_eks_cluster(
            cluster_name="extended-cluster",
            kubernetes_version="1.29",
            account_id=ACCOUNT_ID,
            region=REGION,
        )
        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, EKSClusterResource)

        # Baseline-style forced activation: the ledger opens at the start date.
        resource.eks_state = EKSClusterState.ACTIVE
        director.world.update_resource_state(cluster_arn, ResourceState.ACTIVE, start)
        director._record_billing_change(resource, start)

        director.env.run(until=2 * 3600)
        update_time = director._get_simulation_time()

        assert (
            director.update_eks_cluster_extended_support(cluster_arn, extended_support=True) is True
        )
        assert resource.extended_support is True

        closed = director.interval_ledger.get_intervals(cluster_arn)
        assert closed[-1].end_time == update_time
        assert closed[-1].key[-1] is False
        assert director.interval_ledger.active_intervals[cluster_arn].key[-1] is True

        director.interval_ledger.close_all(update_time + timedelta(hours=1))
        post_update = [
            interval
            for interval in director.interval_ledger.get_intervals(cluster_arn)
            if interval.start_time == update_time
        ]
        assert len(post_update) == 1
        assert post_update[0].key[-1] is True
        assert post_update[0].is_billable is True

    def test_update_rds_refuses_invalid_requests(self, director: FluxDirector) -> None:
        start = director.scenario.simulation.start_date

        mariadb_arn = director.create_rds_instance(
            db_instance_identifier="mariadb-database",
            db_instance_class="db.m5.large",
            engine="mariadb",
            account_id=ACCOUNT_ID,
            region=REGION,
        )
        mysql_arn = director.create_rds_instance(
            db_instance_identifier="mysql-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id=ACCOUNT_ID,
            region=REGION,
        )
        for arn in (mariadb_arn, mysql_arn):
            resource = director.world.get_resource(arn)
            assert isinstance(resource, RDSResource)
            resource.rds_state = RDSState.AVAILABLE
            director.world.update_resource_state(arn, ResourceState.ACTIVE, start)

        # mariadb does not offer RDS Extended Support.
        assert director.update_rds_extended_support(mariadb_arn, extended_support=True) is False
        # The tier is a closed set.
        assert (
            director.update_rds_extended_support(
                mysql_arn, extended_support=True, extended_support_tier="yr4"
            )
            is False
        )
        # Nothing to change is a refusal, not a no-op success.
        assert director.update_rds_extended_support(mysql_arn) is False

    def test_update_eks_cluster_refuses_a_no_op_request(self, director: FluxDirector) -> None:
        start = director.scenario.simulation.start_date
        cluster_arn = director.create_eks_cluster(
            cluster_name="noop-cluster",
            kubernetes_version="1.29",
            account_id=ACCOUNT_ID,
            region=REGION,
        )
        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, EKSClusterResource)
        resource.eks_state = EKSClusterState.ACTIVE
        director.world.update_resource_state(cluster_arn, ResourceState.ACTIVE, start)

        assert director.update_eks_cluster_extended_support(cluster_arn) is False


class TestExtendedSupportGroundTruth:
    """Ground truth must include the surcharge in the hourly cost."""

    def test_ground_truth_adds_the_rds_surcharge(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
        )
        standard = make_rds(f"arn:aws:rds:us-east-1:{ACCOUNT_ID}:db:standard")
        extended = make_rds(
            f"arn:aws:rds:us-east-1:{ACCOUNT_ID}:db:extended",
            extended_support=True,
        )

        delta = observer._get_hourly_cost(extended) - observer._get_hourly_cost(standard)
        # db.m5.large has 2 vCPUs, so Year 1-2 adds 2 x $0.10.
        assert delta == pytest.approx(0.2)

    def test_ground_truth_adds_the_eks_surcharge(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
        )
        standard = make_eks(f"arn:aws:eks:us-east-1:{ACCOUNT_ID}:cluster/standard")
        extended = make_eks(
            f"arn:aws:eks:us-east-1:{ACCOUNT_ID}:cluster/extended",
            extended_support=True,
        )

        delta = observer._get_hourly_cost(extended) - observer._get_hourly_cost(standard)
        assert delta == pytest.approx(0.5)


class TestExtendedSupportCurOutput:
    """End-to-end CUR 2.0 rows for both surcharges."""

    def test_extended_support_rows_are_additive_in_cur(
        self, tmp_path: Path, pricing_loader: PricingLoader
    ) -> None:
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 24,
                "accounts": [
                    {
                        "id": ACCOUNT_ID,
                        "name": "test-account",
                        "regions": [REGION],
                    }
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_rds_instances",
                    "count": 1,
                    "engine": "postgres",
                    "db_instance_class": "db.m5.large",
                    "engine_version": "11",
                    "extended_support": True,
                },
                {
                    "hour": 0,
                    "action": "create_eks_clusters",
                    "count": 1,
                    "cluster_name": "extended-cluster",
                    "extended_support": True,
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
        director.add_observer(cur_observer)

        director.run()
        cur_observer.finalize()

        rows = read_cur2_table(tmp_path).to_pylist()
        assert rows

        rds_surcharge = [
            row
            for row in rows
            if "ExtendedSupport:Yr1-Yr2:PostgreSQL11" in row["line_item_usage_type"]
            and row["line_item_product_code"] == "AmazonRDS"
        ]
        assert rds_surcharge
        for row in rds_surcharge:
            assert row["line_item_usage_amount"] == pytest.approx(2.0)
            assert row["line_item_unblended_cost"] == pytest.approx(0.2)

        eks_surcharge = [
            row
            for row in rows
            if "AmazonEKS-Hours:extendedSupport" in row["line_item_usage_type"]
            and row["line_item_product_code"] == "AmazonEKS"
        ]
        assert eks_surcharge
        for row in eks_surcharge:
            assert row["line_item_usage_amount"] == pytest.approx(1.0)
            assert row["line_item_unblended_cost"] == pytest.approx(0.5)

        # The standard lines still bill: the surcharge is additive, not a replacement.
        rds_instance = [
            row
            for row in rows
            if row["line_item_usage_type"].endswith("InstanceUsage:db.m5.large")
            and row["line_item_product_code"] == "AmazonRDS"
        ]
        assert rds_instance
        assert all(row["line_item_unblended_cost"] == pytest.approx(0.178) for row in rds_instance)

        eks_cluster = [
            row
            for row in rows
            if row["line_item_usage_type"].endswith("AmazonEKS-Hours:perCluster")
            and row["line_item_product_code"] == "AmazonEKS"
        ]
        assert eks_cluster
        assert all(row["line_item_unblended_cost"] == pytest.approx(0.1) for row in eks_cluster)
