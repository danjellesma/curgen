"""CUR 2.0 charge identity, normalization and RIFee rendering.

A CUR 2.0 ``identity_line_item_id`` is a stable 52-character base32 SHA-256 hash
of the charge's identity (not a row ordinal): one resource keeps the same ID
across hours, billing periods and restated snapshots, while
``(identity_line_item_id, identity_time_interval)`` stays unique per row. These
tests run real :class:`~curgen.director.FluxDirector` and
:class:`~curgen.observers.cur2.CUR2Observer` runs and read back the written
Parquet, covering identity stability, RIFee rate/quantity arithmetic, and
uncovered Usage normalization.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EBSResource, EC2Resource, NATGatewayResource, RDSResource
from curgen.observers import cur2 as cur2_module
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig

ACCOUNT = "111122223333"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
LINE_ITEM_ID = re.compile(r"[a-z2-7]{52}")

#: Restated-bill settings that produce partial snapshots with visible usage
#: rows before the final, invoiced execution.
RESTATED = {
    "enabled": True,
    "snapshot_interval_hours": 6,
    "late_arrival_lag_hours": 4,
    "service_lag_hours": {"AmazonEC2": 4},
    "post_close_days": 1,
}


def _build_scenario(
    *,
    start: str = START,
    duration_hours: int,
    events: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    commitments: list[dict[str, Any]] | None = None,
    credits: list[dict[str, Any]] | None = None,
    refunds: list[dict[str, Any]] | None = None,
    tax: list[dict[str, Any]] | None = None,
    discount: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    spot: dict[str, Any] | None = None,
    demand: dict[str, Any] | None = None,
) -> ScenarioConfig:
    """Build a scenario varying only what a CUR 2.0 identity test needs."""
    data: dict[str, Any] = {
        "scenario_name": "cur2-identity",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": start,
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "scripted_events": events or [],
        "commitments": commitments or [],
    }
    if baseline is not None:
        data["baseline"] = {"resources": baseline}
    if credits is not None:
        data["credits"] = credits
    if refunds is not None:
        data["refunds"] = refunds
    if tax is not None:
        data["tax"] = tax
    if discount is not None:
        data["discount"] = discount
    if output is not None:
        data["output"] = output
    if spot is not None:
        data["spot"] = spot
    if demand is not None:
        data["demand"] = demand
    return ScenarioConfig.model_validate(data)


def _run_director(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    name: str = "run",
    jobs: int | None = None,
) -> tuple[Path, FluxDirector]:
    """Run a director with a CUR 2.0 observer, returning the out dir and director."""
    out = tmp_path / name
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            jobs=jobs,
        )
    )
    director.run()
    return out, director


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    name: str = "run",
    jobs: int | None = None,
) -> Path:
    """Run a scenario with a CUR 2.0 observer and return the output directory."""
    return _run_director(tmp_path, scenario, name=name, jobs=jobs)[0]


def _query(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one DuckDB query over every CUR 2.0 period file of a run."""
    files = cur2_parquet_files(out)
    assert files
    paths = ", ".join("'" + str(path).replace("'", "''") + "'" for path in files)
    source = f"read_parquet([{paths}])"
    con = duckdb.connect()
    try:
        return con.execute(sql.replace("$SOURCE", source)).fetchall()
    finally:
        con.close()


def _rich_scenario() -> ScenarioConfig:
    """Twelve hours with commitments, an EDP, adjustments and split cost rows."""
    return _build_scenario(
        start="2026-01-05T00:00:00",
        duration_hours=24,
        baseline=[
            {
                "service": "ec2",
                "account_id": ACCOUNT,
                "count": 2,
                "instance_type": "m5.xlarge",
                "age_days": 30,
                "tags": {"team": "platform", "ecs-cluster": "kelp-ecs"},
            }
        ],
        discount={"type": "edp", "percent": 10},
        commitments=[
            {
                "type": "reserved_instance",
                "name": "ri-m5-large",
                "region": REGION,
                "instance_type": "m5.large",
                "count": 2,
                "scope": "Region",
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "owner_account_id": ACCOUNT,
                "sharing_enabled": True,
                "discount_rate": "0.40",
            },
            {
                "type": "savings_plan",
                "name": "sp-compute",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.05",
                "term": "1yr",
                "payment_option": "No Upfront",
                "owner_account_id": ACCOUNT,
                "sharing_enabled": True,
                "discount_rate": "0.28",
            },
        ],
        credits=[
            {
                "name": "support-credit",
                "amount": "4.00",
                "start": "2026-01-05",
                "expires": "2026-01-07",
                "account_ids": [ACCOUNT],
            }
        ],
        refunds=[
            {
                "name": "goodwill",
                "amount": "0.40",
                "date": "2026-01-05",
                "account_id": ACCOUNT,
                "product_code": "AmazonEC2",
            }
        ],
        tax=[{"tax_type": "USSalesTax", "rate": "0.08"}],
        output={"split_cost_allocation": True},
        events=[
            {
                "hour": 0,
                "action": "create_eks_clusters",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "kelp",
                "kubernetes_version": "1.31",
                "tags": {"team": "platform"},
            },
            {
                "hour": 0,
                "action": "create_eks_nodegroups",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "kelp",
                "nodegroup_name": "general",
                "instance_types": ["m5.large"],
                "desired_size": 2,
                "min_size": 1,
                "max_size": 4,
                "disk_size": 20,
                "tags": {"team": "platform", "service": "nodes-general"},
            },
            {
                "hour": 0,
                "action": "create_ecs_clusters",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "kelp-ecs",
                "tags": {"team": "platform"},
            },
            {
                "hour": 0,
                "action": "create_ecs_services",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "kelp-ecs",
                "service_name": "web",
                "launch_type": "EC2",
                "desired_size": 4,
                "cpu": "512",
                "memory": "1024",
                "tags": {"team": "platform"},
            },
        ],
    )


class TestIdentityLineItemId:
    """Stable hashed IDs across hours, workers, periods and snapshots."""

    def test_repeats_across_hours_for_one_instance(self, tmp_path: Path) -> None:
        scenario = _build_scenario(
            duration_hours=5,
            events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 2,
                    "instance_type": "m5.large",
                }
            ],
        )
        out = _run(tmp_path, scenario)
        rows = read_cur2_table(
            out,
            columns=[
                "line_item_line_item_type",
                "line_item_product_code",
                "line_item_usage_type",
                "line_item_resource_id",
                "identity_line_item_id",
                "identity_time_interval",
            ],
        ).to_pylist()
        usage = [
            row
            for row in rows
            if row["line_item_line_item_type"] == "Usage"
            and row["line_item_product_code"] == "AmazonEC2"
            and row["line_item_usage_type"] == "BoxUsage:m5.large"
        ]
        by_resource: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in usage:
            by_resource[row["line_item_resource_id"]].append(row)
        assert len(by_resource) == 2

        ids_by_resource: dict[str, str] = {}
        for resource_id, resource_rows in by_resource.items():
            assert len(resource_rows) >= 3
            ids = {row["identity_line_item_id"] for row in resource_rows}
            assert len(ids) == 1, resource_id
            (line_id,) = ids
            assert LINE_ITEM_ID.fullmatch(line_id)
            intervals = [row["identity_time_interval"] for row in resource_rows]
            assert len(set(intervals)) == len(resource_rows)
            ids_by_resource[resource_id] = line_id
        assert len(set(ids_by_resource.values())) == 2

    def test_pairs_are_unique_in_a_full_featured_run(self, tmp_path: Path) -> None:
        out = _run(tmp_path, _rich_scenario())
        ids = [row[0] for row in _query(out, "SELECT identity_line_item_id FROM $SOURCE")]
        assert ids
        assert all(LINE_ITEM_ID.fullmatch(line_id) for line_id in ids)

        duplicates = _query(
            out,
            """
            SELECT identity_line_item_id, identity_time_interval, count(*)
            FROM $SOURCE
            GROUP BY 1, 2
            HAVING count(*) > 1
            """,
        )
        assert duplicates == []

        types = {
            row[0] for row in _query(out, "SELECT DISTINCT line_item_line_item_type FROM $SOURCE")
        }
        assert {
            "Usage",
            "DiscountedUsage",
            "RIFee",
            "EdpDiscount",
            "Credit",
            "Tax",
            "Refund",
        } <= types
        split_products = {
            row[0]
            for row in _query(
                out,
                """
                SELECT DISTINCT line_item_product_code FROM $SOURCE
                WHERE split_line_item_parent_resource_id IS NOT NULL
                """,
            )
        }
        assert {"AmazonEKS", "AmazonECS"} <= split_products

    def test_identity_windows_stay_small_without_changing_parquet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Prepare keys in small windows even when all the rows fit in one row group."""
        scenario = _build_scenario(
            duration_hours=12,
            baseline=[
                {"service": "ec2", "count": 2, "instance_type": "m5.large", "state": "running"}
            ],
        )
        original = _run(tmp_path, scenario, name="original")
        sizes: list[int] = []
        prepare = cur2_module._prepare_identity_frame

        def record(frame: pl.DataFrame, **kwargs: Any) -> pl.DataFrame:
            sizes.append(frame.height)
            return prepare(frame, **kwargs)

        monkeypatch.setattr(cur2_module, "_RENDER_CHUNK_ROWS", 8)
        monkeypatch.setattr(cur2_module, "_prepare_identity_frame", record)
        windowed = _run(tmp_path, scenario, name="windowed")
        assert len(sizes) > 1
        assert max(sizes) <= 8
        [expected] = cur2_parquet_files(original)
        [actual] = cur2_parquet_files(windowed)
        assert actual.read_bytes() == expected.read_bytes()

    @pytest.mark.parametrize("hours", [1, 5])
    @pytest.mark.parametrize("rich", [True, False], ids=["rich", "month-boundary"])
    def test_window_width_does_not_change_the_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rich: bool, hours: int
    ) -> None:
        """Windows are a memory setting: cutting mid-day must leave every byte alone.

        The rich scenario covers the row types whose identities or costs are
        worked out per window; the other bills on both sides of a month boundary.
        """
        scenario = (
            _rich_scenario()
            if rich
            else _build_scenario(
                start="2024-01-30T07:00:00",
                duration_hours=60,
                baseline=[{"service": "ec2", "count": 2, "instance_type": "m5.large"}],
            )
        )

        def files(width: timedelta, name: str) -> dict[str, bytes]:
            monkeypatch.setattr(cur2_module, "_window_width", lambda *_args, **_kwargs: width)
            out = _run(tmp_path, scenario, name=name)
            return {
                path.relative_to(out).as_posix(): path.read_bytes()
                for path in sorted(out.rglob("*"))
                if path.is_file()
            }

        whole = files(timedelta(days=31), "whole")
        assert sum(name.endswith(".parquet") for name in whole) == (1 if rich else 2)
        assert files(timedelta(hours=hours), "narrow") == whole

    def test_ids_identical_for_jobs_1_and_4(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chunk_rows = 50
        monkeypatch.setitem(cur2_module._iter_cur2_tables.__kwdefaults__, "chunk_size", chunk_rows)
        serial = _run(tmp_path, _rich_scenario(), name="jobs-1", jobs=1)
        parallel = _run(tmp_path, _rich_scenario(), name="jobs-4", jobs=4)
        columns = ["identity_line_item_id", "identity_time_interval"]
        serial_table = read_cur2_table(serial, columns=columns)
        parallel_table = read_cur2_table(parallel, columns=columns)
        assert serial_table.num_rows > 4 * chunk_rows, "too few chunks to keep 4 workers busy"
        assert serial_table.column("identity_line_item_id").to_pylist() == (
            parallel_table.column("identity_line_item_id").to_pylist()
        )
        assert serial_table.column("identity_time_interval").to_pylist() == (
            parallel_table.column("identity_time_interval").to_pylist()
        )

    def test_ids_stable_across_billing_periods(self, tmp_path: Path) -> None:
        scenario = _build_scenario(
            start="2024-01-31T22:00:00",
            duration_hours=4,
            baseline=[
                {"service": "ec2", "count": 1, "instance_type": "m5.large", "state": "running"}
            ],
        )
        out = _run(tmp_path, scenario)
        files = cur2_parquet_files(out)
        assert [path.parent.name for path in files] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]

        columns = [
            "line_item_line_item_type",
            "line_item_product_code",
            "line_item_usage_type",
            "line_item_operation",
            "line_item_resource_id",
            "identity_line_item_id",
            "identity_time_interval",
        ]
        by_period: dict[str, dict[tuple[Any, ...], str]] = {}
        pairs: list[tuple[str, str]] = []
        for path in files:
            rows = [
                row
                for row in pq.read_table(path, columns=columns, partitioning=None).to_pylist()
                if row["line_item_line_item_type"] == "Usage"
            ]
            assert rows
            by_period[path.parent.name] = {
                (
                    row["line_item_resource_id"],
                    row["line_item_product_code"],
                    row["line_item_usage_type"],
                    row["line_item_operation"],
                ): row["identity_line_item_id"]
                for row in rows
            }
            for row in rows:
                assert LINE_ITEM_ID.fullmatch(row["identity_line_item_id"])
                pairs.append((row["identity_line_item_id"], row["identity_time_interval"]))

        jan = by_period["BILLING_PERIOD=2024-01"]
        feb = by_period["BILLING_PERIOD=2024-02"]
        shared = jan.keys() & feb.keys()
        assert shared
        for key in shared:
            assert jan[key] == feb[key]
        assert len(pairs) == len(set(pairs))

    def test_ids_stable_across_restated_bill_snapshots(self, tmp_path: Path) -> None:
        baseline = [{"service": "ec2", "count": 1, "instance_type": "t3.micro", "state": "running"}]
        restated_scenario = _build_scenario(
            start="2024-01-31T06:00:00",
            duration_hours=30,
            baseline=baseline,
            output={"cur": {"restated_bill": RESTATED}},
        )
        plain_scenario = _build_scenario(
            start="2024-01-31T06:00:00",
            duration_hours=30,
            baseline=baseline,
        )
        restated_run = _run(tmp_path, restated_scenario, name="restated")
        plain_run = _run(tmp_path, plain_scenario, name="plain")

        def usage_key(row: dict[str, Any]) -> tuple[Any, ...]:
            return (
                row["line_item_resource_id"],
                row["line_item_product_code"],
                row["line_item_usage_type"],
                row["line_item_operation"],
                row["identity_time_interval"],
            )

        final_files = cur2_parquet_files(restated_run)
        final_paths = {path.resolve() for path in final_files}
        final_rows = [
            row
            for path in final_files
            for row in pq.read_table(path, partitioning=None).to_pylist()
            if row["line_item_line_item_type"] == "Usage"
        ]
        assert final_rows
        final_ids = {usage_key(row): row["identity_line_item_id"] for row in final_rows}
        assert len(final_ids) == len(final_rows)

        checked_partial_rows = 0
        for path in sorted((restated_run / "cur2" / "data").glob("BILLING_PERIOD=*/*/*.parquet")):
            if path.resolve() in final_paths:
                continue
            partial_rows = [
                row
                for row in pq.read_table(path, partitioning=None).to_pylist()
                if row["line_item_line_item_type"] == "Usage"
            ]
            for row in partial_rows:
                checked_partial_rows += 1
                key = usage_key(row)
                assert key in final_ids
                assert row["identity_line_item_id"] == final_ids[key]
        assert checked_partial_rows > 0

        plain_rows = [
            row
            for row in read_cur2_table(plain_run).to_pylist()
            if row["line_item_line_item_type"] == "Usage"
        ]
        plain_ids = {usage_key(row): row["identity_line_item_id"] for row in plain_rows}
        assert final_ids == plain_ids


class TestRIFeeRateAndNormalization:
    """RIFee rate/quantity arithmetic and uncovered Usage normalization."""

    @pytest.mark.parametrize(
        "payment_option",
        ["All Upfront", "Partial Upfront", "No Upfront"],
    )
    def test_rifee_rate_times_quantity_equals_cost(
        self, tmp_path: Path, payment_option: str
    ) -> None:
        scenario = _build_scenario(
            duration_hours=5,
            baseline=[
                {"service": "ec2", "count": 1, "instance_type": "c5.large", "state": "running"}
            ],
            commitments=[
                {
                    "type": "reserved_instance",
                    "name": "ri-c5-large",
                    "region": REGION,
                    "instance_type": "c5.large",
                    "count": 1,
                    "payment_option": payment_option,
                    "term": "1yr",
                    "discount_rate": "0.25",
                }
            ],
        )
        out = _run(tmp_path, scenario)
        rows = read_cur2_table(
            out,
            columns=[
                "line_item_line_item_type",
                "line_item_unblended_rate",
                "line_item_usage_amount",
                "line_item_unblended_cost",
                "line_item_blended_rate",
                "line_item_net_unblended_rate",
                "line_item_operation",
                "line_item_normalization_factor",
                "line_item_normalized_usage_amount",
                "line_item_line_item_description",
                "reservation_reservation_a_r_n",
            ],
        ).to_pylist()
        fee_rows = [row for row in rows if row["line_item_line_item_type"] == "RIFee"]
        assert len(fee_rows) == 1
        fee = fee_rows[0]

        rate = float(fee["line_item_unblended_rate"])
        quantity = fee["line_item_usage_amount"]
        cost = fee["line_item_unblended_cost"]
        assert rate * quantity == pytest.approx(cost, rel=1e-9, abs=1e-9)
        assert float(fee["line_item_blended_rate"]) == pytest.approx(rate, abs=1e-12)
        assert fee["line_item_net_unblended_rate"] is None
        if payment_option == "All Upfront":
            assert rate == 0.0
        else:
            assert rate > 0.0

        assert fee["line_item_normalization_factor"] == pytest.approx(4.0)
        assert fee["line_item_normalized_usage_amount"] == pytest.approx(4.0 * quantity)
        operation = fee["line_item_operation"]
        assert operation and operation.strip()
        assert re.fullmatch(
            r"USD [0-9.]+ hourly fee per Linux/UNIX \(Amazon VPC\), c5\.large instance",
            fee["line_item_line_item_description"],
        )

        arn = fee["reservation_reservation_a_r_n"]
        assert arn
        covered_operations = {
            row["line_item_operation"]
            for row in rows
            if row["line_item_line_item_type"] == "DiscountedUsage"
            and row["reservation_reservation_a_r_n"] == arn
        }
        assert covered_operations
        assert covered_operations == {operation}

    def test_uncovered_usage_normalization(self, tmp_path: Path) -> None:
        scenario = _build_scenario(
            duration_hours=6,
            baseline=[{"service": "ebs", "count": 1, "volume_type": "gp3", "size_gb": 100}],
            spot={"discount_percent": 65},
            demand={"enabled": False},
            events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "t2.micro",
                },
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                },
                {
                    "hour": 0,
                    "action": "create_rds_instances",
                    "count": 1,
                    "db_instance_class": "db.r4.large",
                    "engine": "postgres",
                    "allocated_storage": 100,
                    "storage_type": "gp3",
                    "multi_az": False,
                },
                {
                    "hour": 0,
                    "action": "create_rds_instances",
                    "count": 1,
                    "db_instance_class": "db.r4.large",
                    "engine": "postgres",
                    "allocated_storage": 100,
                    "storage_type": "gp3",
                    "multi_az": True,
                },
                {
                    "hour": 0,
                    "action": "create_nat_gateways",
                    "count": 1,
                    "data_transfer_gb": 1.0,
                },
            ],
        )
        out, director = _run_director(tmp_path, scenario)
        resources = director.world.get_all_resources()
        rds_single = {r.id for r in resources if isinstance(r, RDSResource) and not r.multi_az}
        rds_multi = {r.id for r in resources if isinstance(r, RDSResource) and r.multi_az}
        spot_ids = {
            r.id for r in resources if isinstance(r, EC2Resource) and r.purchase_option == "spot"
        }
        ebs_ids = {r.id for r in resources if isinstance(r, EBSResource)}
        nat_ids = {r.id for r in resources if isinstance(r, NATGatewayResource)}
        assert len(rds_single) == 1
        assert len(rds_multi) == 1
        assert spot_ids and ebs_ids and nat_ids

        rows = read_cur2_table(
            out,
            columns=[
                "line_item_line_item_type",
                "line_item_product_code",
                "product_instance_type",
                "pricing_unit",
                "line_item_resource_id",
                "line_item_usage_amount",
                "line_item_normalization_factor",
                "line_item_normalized_usage_amount",
            ],
        ).to_pylist()

        t2_rows = [
            row
            for row in rows
            if row["line_item_line_item_type"] == "Usage"
            and row["line_item_product_code"] == "AmazonEC2"
            and row["product_instance_type"] == "t2.micro"
        ]
        assert t2_rows
        for row in t2_rows:
            assert row["line_item_normalization_factor"] == pytest.approx(0.5)
            assert row["line_item_normalized_usage_amount"] == pytest.approx(
                0.5 * row["line_item_usage_amount"]
            )

        def rds_instance_rows(resource_ids: set[str]) -> list[dict[str, Any]]:
            return [
                row
                for row in rows
                if row["line_item_line_item_type"] == "Usage"
                and row["line_item_product_code"] == "AmazonRDS"
                and row["pricing_unit"] == "Hrs"
                and row["product_instance_type"] == "db.r4.large"
                and row["line_item_resource_id"] in resource_ids
            ]

        single_rows = rds_instance_rows(rds_single)
        multi_rows = rds_instance_rows(rds_multi)
        assert single_rows
        assert multi_rows
        for row in single_rows:
            assert row["line_item_normalization_factor"] == pytest.approx(4.0)
            assert row["line_item_normalized_usage_amount"] == pytest.approx(
                4.0 * row["line_item_usage_amount"]
            )
        for row in multi_rows:
            assert row["line_item_normalization_factor"] == pytest.approx(8.0)
            assert row["line_item_normalized_usage_amount"] == pytest.approx(
                8.0 * row["line_item_usage_amount"]
            )

        rds_non_instance = [
            row
            for row in rows
            if row["line_item_product_code"] == "AmazonRDS" and row["pricing_unit"] != "Hrs"
        ]
        assert rds_non_instance
        for row in rds_non_instance:
            assert row["line_item_normalization_factor"] == 0.0
            assert row["line_item_normalized_usage_amount"] == 0.0

        for label, resource_ids in (("EBS", ebs_ids), ("NAT", nat_ids), ("Spot", spot_ids)):
            non_instance = [row for row in rows if row["line_item_resource_id"] in resource_ids]
            assert non_instance, label
            for row in non_instance:
                assert row["line_item_normalization_factor"] == 0.0, label
                assert row["line_item_normalized_usage_amount"] == 0.0, label
