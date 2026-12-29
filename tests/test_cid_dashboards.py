"""AWS's Cloud Intelligence Dashboards views against CURGen's CUR 2.0 output.

The fixture scenario at ``tests/fixtures/cid/scenario.yaml`` is a deterministic
three-day, two-account estate with split cost allocation enabled. One real
``FluxDirector`` run renders its CUR 2.0 Parquet, and the 14 vendored Athena
views under ``tests/fixtures/cid/queries`` are translated to DuckDB by
``tests/cid_helpers.py``.

The tests check that every view builds and returns rows, that no column is
blank on every row and no numeric metric in a ``kpi_*`` view sums to zero, that
the totals reconcile with the raw CUR rows under each view's own filters, and
that a handful of realistic CUR value regressions are caught.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig, load_scenario
from tests.cid_helpers import (
    VIEW_SQL_FILES,
    build_connection,
)

FIXTURE_SCENARIO = Path(__file__).parent / "fixtures" / "cid" / "scenario.yaml"

#: Differences from float summation order in these small fixture totals are
#: ~1e-11 (see the reconciliation tests); anything larger is a real mismatch.
#: The tolerance is deliberately reported rather than hidden in an approx().
RECONCILE_TOLERANCE = 1e-6

EMPTY_VIEWS: dict[str, str] = {
    "kpi_ebs_snap": (
        "CURGen has no EBS snapshot resource or action and emits no "
        "EBS:Snapshot usage type, so the view's filter matches no rows."
    ),
}

#: Columns that are allowed to be blank on every row (or, for kpi_* numeric
#: metrics, to sum to zero). Every entry is asserted to still be needed, so the
#: table cannot go stale; all other columns must be populated and non-zero.
ALLOWED_BLANK: dict[str, dict[str, str]] = {
    "kpi_instance_all": {
        "sagemaker_all_cost": (
            "CURGen does not model Amazon SageMaker "
            "and never emits AmazonSageMaker or MachineLearningSavingsPlans rows."
        ),
        "sagemaker_usage_cost": (
            "CURGen does not model Amazon SageMaker "
            "and never emits AmazonSageMaker or MachineLearningSavingsPlans rows."
        ),
        "sagemaker_ondemand_cost": (
            "CURGen does not model Amazon SageMaker "
            "and never emits AmazonSageMaker or MachineLearningSavingsPlans rows."
        ),
        "sagemaker_commit_savings": (
            "CURGen does not model Amazon SageMaker "
            "and never emits AmazonSageMaker or MachineLearningSavingsPlans rows."
        ),
        "sagemaker_commit_potential_savings": (
            "CURGen does not model Amazon SageMaker "
            "and never emits AmazonSageMaker or MachineLearningSavingsPlans rows."
        ),
        "dynamodb_commit_savings": (
            "CURGen does not model DynamoDB reserved capacity; its DynamoDB "
            "billing modes are PROVISIONED and PAY_PER_REQUEST only, and Reserved "
            "Instances cover only ec2, rds, elasticache, opensearch and redshift."
        ),
        "lambda_graviton_cost": (
            "A scenario cannot choose a Lambda function's architecture, so every "
            "duration row is x86 (AWS marks Arm usage types with -ARM)."
        ),
    },
    "kpi_ebs_storage_all": {
        "ebs_standard_cost": (
            "A scenario cannot create previous-generation magnetic volumes; the "
            "volume types are gp3, gp2, io1, io2, st1 and sc1."
        ),
    },
    "kpi_s3_storage_all": {
        "last_requests": (
            "CURGen bills S3 storage and optional internet transfer only: "
            "create_s3_buckets has no request volume, so no PutObject/GetObject "
            "rows exist and most_recent_request LEFT JOIN yields no last_requests."
        ),
        "s3_put_object_usage_quantity": (
            "CURGen bills no S3 API requests: price_s3 is called without "
            "put_requests/get_requests, so no PutObject request rows exist."
        ),
        "s3_get_object_usage_quantity": (
            "CURGen bills no S3 API requests: price_s3 is called without "
            "put_requests/get_requests, so no GetObject request rows exist."
        ),
        "s3_copy_object_usage_quantity": (
            "CURGen bills no S3 API requests: price_s3 is called without "
            "put_requests/get_requests, so no CopyObject request rows exist."
        ),
        "s3_put_object_replication_usage_quantity": (
            "CURGen emits no S3 replication operations or PutObjectForRepl requests."
        ),
        "s3_standard-ia_tier1_cost": (
            "CURGen emits no S3 Standard-IA request or retrieval usage types "
            "(Requests-SIA-Tier1/Tier2, Retrieval-SIA); it bills no S3 API requests."
        ),
        "s3_standard-ia_tier2_cost": (
            "CURGen emits no S3 Standard-IA request or retrieval usage types "
            "(Requests-SIA-Tier1/Tier2, Retrieval-SIA); it bills no S3 API requests."
        ),
        "s3_standard-ia_retrieval_cost": (
            "CURGen emits no S3 Standard-IA request or retrieval usage types "
            "(Requests-SIA-Tier1/Tier2, Retrieval-SIA); it bills no S3 API requests."
        ),
        "s3_reduced_redundancy_storage_cost": (
            "CURGen's S3StorageClass enum has no REDUCED_REDUNDANCY member; it "
            "models STANDARD, STANDARD_IA, ONEZONE_IA, GLACIER, GLACIER_IR, "
            "DEEP_ARCHIVE and INTELLIGENT_TIERING."
        ),
        "s3_reduced_redundancy_storage_usage_quantity": (
            "CURGen's S3StorageClass enum has no REDUCED_REDUNDANCY member; it "
            "models STANDARD, STANDARD_IA, ONEZONE_IA, GLACIER, GLACIER_IR, "
            "DEEP_ARCHIVE and INTELLIGENT_TIERING."
        ),
        "s3_glacier_instant_retrieval_tier1_cost": (
            "CURGen emits no S3 Glacier Instant Retrieval request or retrieval "
            "usage types (Requests-GIR-Tier1/Tier2, Retrieval-SIA-GIR)."
        ),
        "s3_glacier_instant_retrieval_tier2_cost": (
            "CURGen emits no S3 Glacier Instant Retrieval request or retrieval "
            "usage types (Requests-GIR-Tier1/Tier2, Retrieval-SIA-GIR)."
        ),
        "s3_glacier_instant_retrieval_retrieval_cost": (
            "CURGen emits no S3 Glacier Instant Retrieval request or retrieval "
            "usage types (Requests-GIR-Tier1/Tier2, Retrieval-SIA-GIR)."
        ),
        "s3_early_delete_cost": (
            "CURGen emits no S3 EarlyDelete usage type or operation; price_s3 "
            "bills storage, requests (unused) and data transfer out only."
        ),
        "s3_transition_usage_quantity": (
            "CURGen emits no S3 lifecycle Transition usage types or operations."
        ),
    },
    "scad_cca_summary_view": {
        "database_engine": (
            "scad_cca_summary_view hardcodes NULL for database_engine on split "
            "cost rows, and the fixture's only Kubernetes-labelled non-container "
            "row is an Application Load Balancer, which has no database_engine."
        ),
    },
}

_NUMERIC_TYPE = re.compile(
    r"^(?:DOUBLE|FLOAT|REAL|DECIMAL|NUMERIC|BIGINT|INTEGER|SMALLINT|TINYINT|"
    r"HUGEINT|UBIGINT|UINTEGER|USMALLINT|UTINYINT|UHUGEINT)\b",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class CidRun:
    """One completed fixture run."""

    output_dir: Path
    scenario: ScenarioConfig
    parquet_paths: list[Path]
    end: datetime


def _fixture_end(scenario: ScenarioConfig) -> datetime:
    """End of the simulated window, the instant current_timestamp is pinned to."""
    return scenario.simulation.start_date + timedelta(hours=scenario.simulation.duration_hours)


def _month_start(end: datetime, *, months_back: int) -> date:
    """First day of the month ``months_back`` before the end's month."""
    total = end.year * 12 + (end.month - 1) - months_back
    year, month_index = divmod(total, 12)
    return date(year, month_index + 1, 1)


@pytest.fixture(scope="module")
def cid_run(tmp_path_factory: pytest.TempPathFactory) -> CidRun:
    """Run the CID fixture scenario once with split cost allocation on."""
    output_dir = tmp_path_factory.mktemp("cid_dashboards")
    scenario = load_scenario(str(FIXTURE_SCENARIO))
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    parquet_paths = cur2_parquet_files(output_dir)
    assert parquet_paths, f"CID fixture run produced no CUR 2.0 Parquet in {output_dir}"
    return CidRun(
        output_dir=output_dir,
        scenario=scenario,
        parquet_paths=parquet_paths,
        end=_fixture_end(scenario),
    )


@pytest.fixture(scope="module")
def cid_conn(cid_run: CidRun) -> Iterator[duckdb.DuckDBPyConnection]:
    """A DuckDB connection with every vendored CID view created."""
    conn = build_connection(cid_run.parquet_paths, end=cid_run.end)
    try:
        yield conn
    finally:
        conn.close()


def _is_numeric(column_type: str) -> bool:
    """Whether a DuckDB DESCRIBE type is one of the numeric metric types."""
    return _NUMERIC_TYPE.match(column_type) is not None


def _view_health_problems(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Check every view's shape, blanks, kpi zero sums and ALLOWED_BLANK freshness.

    Returns human-readable problems; an empty list means every view built,
    returned rows (or was expected empty), and every column is populated or
    explicitly allowed with a still-needed entry.
    """
    problems: list[str] = []
    known_views = {name for name, _ in VIEW_SQL_FILES}
    for view_name in sorted(ALLOWED_BLANK):
        if view_name not in known_views:
            problems.append(f"ALLOWED_BLANK names unknown view {view_name!r}")

    for view_name, _ in VIEW_SQL_FILES:
        try:
            described = conn.execute(f"DESCRIBE {view_name}").fetchall()
            count = int(conn.execute(f"SELECT count(*) FROM {view_name}").fetchone()[0])
        except duckdb.Error as exc:
            problems.append(f"{view_name}: build/query failed: {exc}")
            continue

        if view_name in EMPTY_VIEWS:
            if count != 0:
                problems.append(
                    f"{view_name}: documented in EMPTY_VIEWS but returned {count} rows "
                    f"({EMPTY_VIEWS[view_name]})"
                )
            continue
        if count == 0:
            problems.append(f"{view_name}: returned no rows")

        columns = [(row[0], str(row[1])) for row in described]
        column_names = [name for name, _ in columns]
        allowed = ALLOWED_BLANK.get(view_name, {})

        if count > 0:
            nonblank_select = ", ".join(
                f"count(nullif(cast(\"{name}\" as varchar), ''))" for name in column_names
            )
            nonblank_counts = conn.execute(f"SELECT {nonblank_select} FROM {view_name}").fetchone()
            blank_columns = {
                name
                for name, nonblank in zip(column_names, nonblank_counts, strict=True)
                if int(nonblank) == 0
            }

            zero_columns: set[str] = set()
            if view_name.startswith("kpi_"):
                numeric_columns = [
                    name for name, column_type in columns if _is_numeric(column_type)
                ]
                if numeric_columns:
                    sum_select = ", ".join(f'sum("{name}")' for name in numeric_columns)
                    sums = conn.execute(f"SELECT {sum_select} FROM {view_name}").fetchone()
                    zero_columns = {
                        name
                        for name, total in zip(numeric_columns, sums, strict=True)
                        if total is None or float(total) == 0.0
                    }

            for column in sorted(blank_columns - set(allowed)):
                problems.append(
                    f"{view_name}.{column}: blank (NULL or '') on every row; "
                    "populate it or add to ALLOWED_BLANK with a true reason"
                )
            for column in sorted(zero_columns - set(allowed)):
                problems.append(
                    f"{view_name}.{column}: kpi numeric column sums to zero; "
                    "populate it or add to ALLOWED_BLANK with a true reason"
                )

            still_bad = blank_columns | zero_columns
            for column, reason in sorted(allowed.items()):
                if column not in column_names:
                    problems.append(
                        f"ALLOWED_BLANK[{view_name!r}][{column!r}] names a missing column"
                    )
                elif column not in still_bad:
                    problems.append(
                        f"ALLOWED_BLANK[{view_name!r}][{column!r}] is stale: no longer "
                        f"blank or zero-sum ({reason})"
                    )
    return problems


def _scalar(conn: duckdb.DuckDBPyConnection, sql: str) -> float:
    """Execute a single-row single-column numeric query."""
    row = conn.execute(sql).fetchone()
    assert row is not None and row[0] is not None, f"query returned NULL total: {sql}"
    return float(row[0])


def _assert_reconciles(label: str, view_value: float, raw_value: float) -> None:
    """Assert two independently computed totals agree within float rounding."""
    difference = view_value - raw_value
    assert abs(difference) <= RECONCILE_TOLERANCE, (
        f"{label}: view total {view_value!r} != raw CUR total {raw_value!r} "
        f"(difference {difference!r}, tolerance {RECONCILE_TOLERANCE})"
    )


#: Raw-CUR amortized-cost definition used by summary_view, written from the
#: raw columns (not read back from the view).
_SUMMARY_AMORTIZED_CASE = """
CASE
  WHEN line_item_line_item_type = 'SavingsPlanCoveredUsage'
    THEN savings_plan_savings_plan_effective_cost
  WHEN line_item_line_item_type = 'SavingsPlanRecurringFee'
    THEN savings_plan_total_commitment_to_date - savings_plan_used_commitment
  WHEN line_item_line_item_type = 'SavingsPlanNegation' THEN 0
  WHEN line_item_line_item_type = 'SavingsPlanUpfrontFee' THEN 0
  WHEN line_item_line_item_type = 'DiscountedUsage' THEN reservation_effective_cost
  WHEN line_item_line_item_type = 'RIFee'
    THEN reservation_unused_amortized_upfront_fee_for_billing_period
         + reservation_unused_recurring_fee
  WHEN line_item_line_item_type = 'Fee'
       AND coalesce(reservation_reservation_a_r_n, '') <> '' THEN 0
  WHEN line_item_line_item_type = 'Refund'
       AND line_item_product_code = 'ComputeSavingsPlans'
       AND line_item_line_item_description
           LIKE 'Refund for one-time fee for Savings Plan ID%' THEN 0
  ELSE line_item_unblended_cost
END
"""


def _kpi_instance_amortized_case() -> str:
    """kpi_instance_all's amortized-cost CASE over raw CUR columns."""
    return """
    CASE
      WHEN line_item_line_item_type = 'SavingsPlanCoveredUsage'
        THEN savings_plan_savings_plan_effective_cost
      WHEN line_item_line_item_type = 'SavingsPlanRecurringFee'
        THEN savings_plan_total_commitment_to_date - savings_plan_used_commitment
      WHEN line_item_line_item_type = 'SavingsPlanNegation' THEN 0
      WHEN line_item_line_item_type = 'SavingsPlanUpfrontFee' THEN 0
      WHEN line_item_line_item_type = 'DiscountedUsage' THEN reservation_effective_cost
      WHEN line_item_line_item_type = 'RIFee'
        THEN reservation_unused_amortized_upfront_fee_for_billing_period
             + reservation_unused_recurring_fee
      WHEN line_item_line_item_type = 'Fee'
           AND coalesce(reservation_reservation_a_r_n, '') <> '' THEN 0
      ELSE line_item_unblended_cost
    END
    """


def _kpi_instance_adjusted_amortized_case() -> str:
    """kpi_instance_all's adjusted_amortized_cost CASE over raw CUR columns."""
    return """
    CASE
      WHEN line_item_usage_type LIKE '%Spot%'
           AND pricing_public_on_demand_cost > 0
        THEN pricing_public_on_demand_cost
      WHEN line_item_line_item_type = 'SavingsPlanCoveredUsage'
        THEN pricing_public_on_demand_cost
      WHEN line_item_line_item_type = 'SavingsPlanRecurringFee'
        THEN savings_plan_total_commitment_to_date - savings_plan_used_commitment
      WHEN line_item_line_item_type = 'SavingsPlanNegation' THEN 0
      WHEN line_item_line_item_type = 'SavingsPlanUpfrontFee' THEN 0
      WHEN line_item_line_item_type = 'DiscountedUsage'
        THEN pricing_public_on_demand_cost
      WHEN line_item_line_item_type = 'RIFee'
        THEN reservation_unused_amortized_upfront_fee_for_billing_period
             + reservation_unused_recurring_fee
      WHEN line_item_line_item_type = 'Fee'
           AND coalesce(reservation_reservation_a_r_n, '') <> '' THEN 0
      ELSE line_item_unblended_cost
    END
    """


_KPI_INSTANCE_FILTER = """
    CAST(concat(billing_period, '-01') AS date) >= DATE '{threshold}'
    AND bill_payer_account_id <> ''
    AND line_item_resource_id <> ''
    AND product_servicecode <> 'AWSDataTransfer'
    AND coalesce(line_item_usage_type, '') NOT LIKE '%DataXfer%'
    AND (
      line_item_line_item_type LIKE '%Usage%'
      OR line_item_line_item_type = 'RIFee'
      OR line_item_line_item_type = 'SavingsPlanRecurringFee'
    )
    AND (
      (
        line_item_product_code = 'AmazonEC2'
        AND coalesce(product_instance_type, '') <> ''
        AND line_item_operation LIKE '%RunInstances%'
      )
      OR (
        line_item_product_code = 'AmazonElastiCache'
        AND coalesce(product_instance_type, '') <> ''
      )
      OR (
        line_item_product_code = 'AmazonES'
        AND coalesce(product_instance_type, '') <> ''
      )
      OR (
        line_item_product_code = 'AmazonRDS'
        AND coalesce(product_instance_type, '') <> ''
      )
      OR (
        line_item_product_code = 'AmazonRedshift'
        AND coalesce(product_instance_type, '') <> ''
      )
      OR (
        line_item_product_code = 'AmazonDynamoDB'
        AND line_item_operation IN ('CommittedThroughput', 'PayPerRequestThroughput')
        AND (
          line_item_usage_type LIKE '%ReadCapacityUnit-Hrs%'
          OR line_item_usage_type LIKE '%WriteCapacityUnit-Hrs%'
        )
        AND coalesce(line_item_usage_type, '') NOT LIKE '%Repl%'
      )
      OR (
        line_item_product_code = 'AWSLambda'
        AND line_item_usage_type LIKE '%Lambda-Provisioned-GB-Second%'
      )
      OR (
        line_item_product_code = 'AWSLambda'
        AND line_item_usage_type LIKE '%Lambda-GB-Second%'
      )
      OR (
        line_item_product_code = 'AWSLambda'
        AND line_item_usage_type LIKE '%Lambda-Provisioned-Concurrency%'
      )
      OR line_item_usage_type LIKE '%Fargate%'
      OR (
        line_item_product_code = 'AmazonSageMaker'
        AND coalesce(product_instance_type, '') <> ''
      )
      OR line_item_product_code = 'ComputeSavingsPlans'
      OR line_item_product_code = 'MachineLearningSavingsPlans'
    )
"""


def _split_cost_problems(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Compare scad_cca_summary_view split totals to raw split cost columns.

    Raw rows are grouped by operation: ``EKSPod-EC2`` is EKS and ``ECSTask-EC2``
    is ECS-on-EC2 (Fargate rows in the view carry their own billed cost rather
    than split_line_item_* columns, so the view side matches the same two
    product/operation groups). Both split and unused cost are included, for the
    amortized, net and public-on-demand bases.
    """
    raw_rows = conn.execute(
        """
        SELECT
          CASE line_item_operation
            WHEN 'EKSPod-EC2' THEN 'EKS'
            WHEN 'ECSTask-EC2' THEN 'ECS'
          END AS platform,
          sum(split_line_item_split_cost),
          sum(split_line_item_unused_cost),
          sum(CASE WHEN COALESCE(split_line_item_net_split_cost, 0) > 0
                   THEN split_line_item_net_split_cost ELSE split_line_item_split_cost END),
          sum(CASE WHEN COALESCE(split_line_item_net_unused_cost, 0) > 0
                   THEN split_line_item_net_unused_cost ELSE split_line_item_unused_cost END),
          sum(split_line_item_public_on_demand_split_cost),
          sum(split_line_item_public_on_demand_unused_cost)
        FROM cur2
        WHERE line_item_operation IN ('EKSPod-EC2', 'ECSTask-EC2')
        GROUP BY 1
        """
    ).fetchall()
    raw = {str(row[0]): [float(value or 0.0) for value in row[1:]] for row in raw_rows}

    view_rows = conn.execute(
        """
        SELECT
          CASE operation
            WHEN 'EKS Pods on EC2' THEN 'EKS'
            WHEN 'ECS Tasks on EC2' THEN 'ECS'
          END AS platform,
          sum(
            amortized_split_cpu_cost + amortized_split_memory_cost
            + amortized_split_gpu_cost
          ),
          sum(
            amortized_split_unused_cpu_cost + amortized_split_unused_memory_cost
            + amortized_split_unused_gpu_cost
          ),
          sum(
            net_amortized_split_cpu_cost + net_amortized_split_memory_cost
            + net_amortized_split_gpu_cost
          ),
          sum(
            net_amortized_split_unused_cpu_cost + net_amortized_split_unused_memory_cost
            + net_amortized_split_unused_gpu_cost
          ),
          sum(
            public_on_demand_split_cpu_cost + public_on_demand_split_memory_cost
            + public_on_demand_split_gpu_cost
          ),
          sum(
            public_on_demand_split_unused_cpu_cost
            + public_on_demand_split_unused_memory_cost
            + public_on_demand_split_unused_gpu_cost
          )
        FROM scad_cca_summary_view
        WHERE operation IN ('EKS Pods on EC2', 'ECS Tasks on EC2')
        GROUP BY 1
        """
    ).fetchall()
    view = {str(row[0]): [float(value or 0.0) for value in row[1:]] for row in view_rows}

    problems: list[str] = []
    for platform in ("EKS", "ECS"):
        if platform not in raw:
            problems.append(f"raw CUR: no split cost rows for {platform}")
            continue
        if platform not in view:
            problems.append(f"scad_cca_summary_view: no rows for {platform}")
            continue
        raw_split, raw_unused, raw_net, raw_net_unused, raw_public, raw_public_unused = raw[
            platform
        ]
        (
            view_split,
            view_unused,
            view_net,
            view_net_unused,
            view_public,
            view_public_unused,
        ) = view[platform]
        for label, view_value, raw_value in (
            ("amortized", view_split + view_unused, raw_split + raw_unused),
            ("net amortized", view_net + view_net_unused, raw_net + raw_net_unused),
            (
                "public on demand",
                view_public + view_public_unused,
                raw_public + raw_public_unused,
            ),
        ):
            difference = view_value - raw_value
            if abs(difference) > RECONCILE_TOLERANCE:
                problems.append(
                    f"scad_cca_summary_view {platform} {label} split+unused cost "
                    f"{view_value!r} != raw CUR {raw_value!r} "
                    f"(difference {difference!r})"
                )
    for platform in ("EKS", "ECS"):
        if platform in raw and sum(raw[platform][:2]) <= 0:
            problems.append(f"raw CUR: {platform} split cost is zero; fixture lost split rows")
    return problems


def _labelled_cost_problems(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Compare the container view's labelled non-container cost to the raw CUR.

    The view finds these rows through the normalized ``resource_tags`` name
    ``user_app_kubernetes_io_name``. The raw side finds them through the
    ``tags`` column, which keeps the original ``app.kubernetes.io/name`` key.
    """
    view_cost = conn.execute(
        """
        SELECT coalesce(sum(unblended_cost), 0)
        FROM scad_cca_summary_view
        WHERE workload_type = 'Other AWS Services'
        """
    ).fetchone()
    raw_cost = _scalar(
        conn,
        """
        SELECT sum(line_item_unblended_cost)
        FROM cur2
        WHERE coalesce(tags['resourceTags/app.kubernetes.io/name'], '') <> ''
          AND line_item_product_code NOT IN ('AmazonEKS', 'AmazonECS')
        """,
    )
    assert view_cost is not None
    assert raw_cost > 0, "the fixture lost its labelled load balancer"
    if abs(float(view_cost[0]) - raw_cost) > RECONCILE_TOLERANCE:
        return [f"labelled cost: view {view_cost[0]!r} != raw CUR {raw_cost!r}"]
    return []


def test_views_build_have_rows_and_populated_columns(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """Requirements (a) and (b): every view builds and no column is missing.

    A column fails when it is NULL/'' on every row, or when a numeric metric
    column in a kpi_* view sums to zero, unless it is documented in
    ALLOWED_BLANK. An ALLOWED_BLANK entry that is no longer needed also fails,
    so the table cannot go stale.
    """
    problems = _view_health_problems(cid_conn)
    assert problems == [], "CID view health problems:\n" + "\n".join(problems)


def test_summary_view_unblended_cost_equals_cur_total(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """summary_view's unblended total equals the CUR's total unblended cost."""
    view_total = _scalar(cid_conn, "SELECT sum(unblended_cost) FROM summary_view")
    raw_total = _scalar(cid_conn, "SELECT sum(line_item_unblended_cost) FROM cur2")
    _assert_reconciles("summary_view unblended cost", view_total, raw_total)


def test_summary_view_amortized_cost_matches_raw_columns(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """summary_view's amortized total matches the raw-CUR amortized formula.

    The raw formula is evaluated directly over cur2's line-item type and
    commitment columns, not read back from summary_view. All rows are inside
    the view's seven-month window; split cost rows have zero unblended cost.
    """
    view_total = _scalar(cid_conn, "SELECT sum(amortized_cost) FROM summary_view")
    raw_total = _scalar(
        cid_conn,
        f"SELECT sum({_SUMMARY_AMORTIZED_CASE}) FROM cur2",
    )
    _assert_reconciles("summary_view amortized cost", view_total, raw_total)


def test_resource_view_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """resource_view reconciles under its own filter.

    Filter: line_item_usage_start_date within the last 30 days of the simulated
    window, non-empty resource ID, and operation not EKSPod-EC2/ECSTask-EC2.
    """
    threshold = cid_run.end.date() - timedelta(days=30)
    where = f"""
        coalesce(line_item_resource_id, '') <> ''
        AND coalesce(line_item_operation, '') NOT IN ('EKSPod-EC2', 'ECSTask-EC2')
        AND line_item_usage_start_date >= TIMESTAMP '{threshold} 00:00:00'
    """
    view_row = cid_conn.execute(
        """
        SELECT
          sum(unblended_cost),
          sum(reservation_effective_cost),
          sum(savings_plan_effective_cost)
        FROM resource_view
        """
    ).fetchone()
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_unblended_cost),
          sum(reservation_effective_cost),
          sum(savings_plan_savings_plan_effective_cost)
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        ("resource_view unblended cost", "resource reservation effective", "resource SP effective"),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_hourly_view_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """hourly_view reconciles under its own filter.

    Filter: usage start within the last 30 days, line_item_type in
    Usage/SavingsPlanCoveredUsage/DiscountedUsage, and operation not
    EKSPod-EC2/ECSTask-EC2.
    """
    threshold = cid_run.end.date() - timedelta(days=30)
    where = f"""
        line_item_usage_start_date >= TIMESTAMP '{threshold} 00:00:00'
        AND line_item_line_item_type IN
            ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')
        AND coalesce(line_item_operation, '') NOT IN ('EKSPod-EC2', 'ECSTask-EC2')
    """
    view_row = cid_conn.execute(
        """
        SELECT
          sum(unblended_cost),
          sum(reservation_effective_cost),
          sum(savings_plan_effective_cost)
        FROM hourly_view
        """
    ).fetchone()
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_unblended_cost),
          sum(reservation_effective_cost),
          sum(savings_plan_savings_plan_effective_cost)
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        ("hourly_view unblended cost", "hourly reservation effective", "hourly SP effective"),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_ec2_running_cost_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """ec2_running_cost reconciles under its EC2 RunInstances filter.

    Filter: billing period start from the previous month, AmazonEC2,
    product_servicecode != AWSDataTransfer, operation LIKE RunInstances,
    usage type not DataXfer, and usage/discount/SP-covered line-item types.
    """
    threshold = _month_start(cid_run.end, months_back=1)
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(
            CASE
              WHEN line_item_line_item_type = 'SavingsPlanCoveredUsage'
                THEN savings_plan_savings_plan_effective_cost
              WHEN line_item_line_item_type = 'DiscountedUsage'
                THEN reservation_effective_cost
              WHEN line_item_line_item_type = 'Usage'
                THEN line_item_unblended_cost
              ELSE 0
            END
          ),
          round(sum(line_item_usage_amount), 2)
        FROM cur2
        WHERE bill_billing_period_start_date >= TIMESTAMP '{threshold} 00:00:00'
          AND line_item_product_code = 'AmazonEC2'
          AND product_servicecode <> 'AWSDataTransfer'
          AND line_item_operation LIKE '%RunInstances%'
          AND line_item_usage_type NOT LIKE '%DataXfer%'
          AND line_item_line_item_type IN
              ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')
        """
    ).fetchone()
    view_row = cid_conn.execute(
        "SELECT sum(amortized_cost), sum(usage_quantity) FROM ec2_running_cost"
    ).fetchone()
    assert view_row is not None and raw_row is not None
    _assert_reconciles("ec2_running_cost amortized cost", float(view_row[0]), float(raw_row[0]))
    _assert_reconciles("ec2_running_cost usage quantity", float(view_row[1]), float(raw_row[1]))


def test_compute_savings_plan_eligible_spend_reconciles(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """compute_savings_plan_eligible_spend reconciles under its own filter.

    Filter: previous month's billing period, usage start before the day before
    the window end, line-item type Usage, not data transfer/Spot, and
    RunInstances EC2 or Lambda duration/provisioned or Fargate usage.
    """
    month_start = _month_start(cid_run.end, months_back=1)
    cutoff = cid_run.end.date() - timedelta(days=1)
    raw_total = _scalar(
        cid_conn,
        f"""
        SELECT sum(line_item_unblended_cost)
        FROM cur2
        WHERE bill_billing_period_start_date >= TIMESTAMP '{month_start} 00:00:00'
          AND line_item_usage_start_date < TIMESTAMP '{cutoff} 00:00:00'
          AND line_item_line_item_type = 'Usage'
          AND product_servicecode <> 'AWSDataTransfer'
          AND line_item_usage_type NOT LIKE '%Spot%'
          AND line_item_usage_type NOT LIKE '%DataXfer%'
          AND (
            (
              line_item_product_code = 'AmazonEC2'
              AND line_item_operation LIKE '%RunInstances%'
            )
            OR (
              line_item_product_code = 'AWSLambda'
              AND (
                line_item_usage_type LIKE '%Lambda-GB-Second%'
                OR line_item_usage_type LIKE '%Lambda-Provisioned-GB-Second%'
                OR line_item_usage_type LIKE '%Lambda-Provisioned-Concurrency%'
              )
            )
            OR line_item_usage_type LIKE '%Fargate%'
          )
        """,
    )
    view_total = _scalar(
        cid_conn, "SELECT sum(unblended_cost) FROM compute_savings_plan_eligible_spend"
    )
    _assert_reconciles("compute_savings_plan_eligible_spend unblended cost", view_total, raw_total)


def test_s3_view_reconciles_with_its_storage_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """s3_view reconciles under its storage-operation and time filter.

    Filter: billing period start from three months before the window end's
    month, usage start before the day before the window end, operation
    containing Storage, and AmazonS3/AmazonGlacier product codes.
    """
    month_start = _month_start(cid_run.end, months_back=3)
    cutoff = cid_run.end.date() - timedelta(days=1)
    where = f"""
        bill_billing_period_start_date >= TIMESTAMP '{month_start} 00:00:00'
        AND line_item_usage_start_date < TIMESTAMP '{cutoff} 00:00:00'
        AND line_item_operation LIKE '%Storage%'
        AND (
          line_item_product_code LIKE '%AmazonGlacier%'
          OR line_item_product_code LIKE '%AmazonS3%'
        )
    """
    view_row = cid_conn.execute(
        "SELECT sum(unblended_cost), sum(usage_quantity), sum(public_cost) FROM s3_view"
    ).fetchone()
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_unblended_cost),
          sum(
            CASE
              WHEN line_item_line_item_type = 'Usage' THEN line_item_usage_amount
              ELSE 0
            END
          ),
          sum(pricing_public_on_demand_cost)
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        ("s3_view unblended cost", "s3_view usage quantity", "s3_view public cost"),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_kpi_instance_all_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """kpi_instance_all totals reconcile under its cur_all row filter.

    Filter: billing period within three months of the window end's month,
    non-empty payer/resource IDs, no AWSDataTransfer product servicecode or
    DataXfer usage type, usage/RIFee/SavingsPlanRecurringFee line-item types,
    and the view's per-service instance/usage conditions. The view groups rows,
    so its usage/amortized/adjusted-amortized/public totals are compared to the
    sum of the same raw formulas over every matching raw row.
    """
    threshold = _month_start(cid_run.end, months_back=3)
    where = _KPI_INSTANCE_FILTER.format(threshold=threshold)
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_usage_amount),
          sum({_kpi_instance_amortized_case()}),
          sum({_kpi_instance_adjusted_amortized_case()}),
          sum(pricing_public_on_demand_cost)
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    view_row = cid_conn.execute(
        """
        SELECT
          sum(usage_quantity),
          sum(amortized_cost),
          sum(adjusted_amortized_cost),
          sum(public_cost)
        FROM kpi_instance_all
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        (
            "kpi_instance_all usage quantity",
            "kpi_instance_all amortized cost",
            "kpi_instance_all adjusted amortized cost",
            "kpi_instance_all public cost",
        ),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_kpi_ebs_storage_all_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """kpi_ebs_storage_all cost and usage reconcile under its EBS filter.

    Filter: AmazonEC2 Usage rows with non-empty payer/account IDs, billing
    period within three months, a non-empty product volume_api_name, and EBS
    usage type that is not a snapshot.
    """
    threshold = _month_start(cid_run.end, months_back=3)
    where = f"""
        line_item_product_code = 'AmazonEC2'
        AND line_item_line_item_type = 'Usage'
        AND coalesce(bill_payer_account_id, '') <> ''
        AND coalesce(line_item_usage_account_id, '') <> ''
        AND CAST(concat(billing_period, '-01') AS date) >= DATE '{threshold}'
        AND coalesce(product['volume_api_name'], '') <> ''
        AND coalesce(line_item_usage_type, '') NOT LIKE '%Snap%'
        AND line_item_usage_type LIKE '%EBS%'
    """
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_unblended_cost),
          sum(
            CASE
              WHEN (pricing_unit = 'GB-Mo' OR pricing_unit = 'GB-month')
                   AND line_item_usage_type LIKE '%EBS:VolumeUsage%'
                THEN line_item_usage_amount
              ELSE 0
            END
          ),
          sum(
            CASE
              WHEN pricing_unit = 'IOPS-Mo' AND line_item_usage_type LIKE '%IOPS%'
                THEN line_item_usage_amount
              ELSE 0
            END
          ),
          sum(
            CASE
              WHEN pricing_unit = 'GiBps-mo'
                   AND line_item_usage_type LIKE '%Throughput%'
                THEN line_item_usage_amount
              ELSE 0
            END
          )
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    view_row = cid_conn.execute(
        """
        SELECT
          sum(ebs_all_cost),
          sum(usage_storage_gb_mo),
          sum(usage_iops_mo),
          sum(usage_throughput_gibps_mo)
        FROM kpi_ebs_storage_all
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        (
            "kpi_ebs_storage_all cost",
            "kpi_ebs_storage_all storage usage",
            "kpi_ebs_storage_all IOPS usage",
            "kpi_ebs_storage_all throughput usage",
        ),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_kpi_s3_storage_all_reconciles_with_its_filter(
    cid_conn: duckdb.DuckDBPyConnection,
    cid_run: CidRun,
) -> None:
    """kpi_s3_storage_all cost and storage usage reconcile under its filter.

    Filter: non-empty payer/resource IDs, Usage-like line-item type,
    AmazonS3/AmazonGlacier product code, and billing month within three months
    of the window end's month.
    """
    threshold = _month_start(cid_run.end, months_back=3)
    where = f"""
        coalesce(bill_payer_account_id, '') <> ''
        AND coalesce(line_item_resource_id, '') <> ''
        AND line_item_line_item_type LIKE '%Usage%'
        AND (
          line_item_product_code LIKE '%AmazonGlacier%'
          OR line_item_product_code LIKE '%AmazonS3%'
        )
        AND CAST(
          concat(
            split_part(billing_period, '-', 1),
            '-',
            split_part(billing_period, '-', 2),
            '-01'
          ) AS date
        ) >= DATE '{threshold}'
    """
    raw_row = cid_conn.execute(
        f"""
        SELECT
          sum(line_item_unblended_cost),
          sum(
            CASE
              WHEN pricing_unit = 'GB-Mo' AND line_item_operation LIKE '%Storage%'
                THEN line_item_unblended_cost
              ELSE 0
            END
          ),
          sum(
            CASE
              WHEN pricing_unit = 'GB-Mo' AND line_item_operation LIKE '%Storage%'
                THEN line_item_usage_amount
              ELSE 0
            END
          )
        FROM cur2
        WHERE {where}
        """
    ).fetchone()
    view_row = cid_conn.execute(
        """
        SELECT
          sum(s3_all_cost),
          sum(s3_all_storage_cost),
          sum(s3_all_storage_usage_quantity)
        FROM kpi_s3_storage_all
        """
    ).fetchone()
    assert view_row is not None and raw_row is not None
    for label, view_value, raw_value in zip(
        (
            "kpi_s3_storage_all cost",
            "kpi_s3_storage_all storage cost",
            "kpi_s3_storage_all storage usage",
        ),
        view_row,
        raw_row,
        strict=True,
    ):
        _assert_reconciles(label, float(view_value or 0.0), float(raw_value or 0.0))


def test_kpi_ebs_snap_empty_matches_no_snapshot_rows(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """The documented empty view is empty because no snapshot rows exist."""
    raw_rows = _scalar(
        cid_conn,
        """
        SELECT count(*)
        FROM cur2
        WHERE line_item_usage_type LIKE '%EBS:Snapshot%'
        """,
    )
    view_rows = _scalar(cid_conn, "SELECT count(*) FROM kpi_ebs_snap")
    assert raw_rows == 0.0 and view_rows == 0.0


def test_scad_cca_split_costs_reconcile_with_raw_split_rows(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """scad_cca_summary_view split+unused cost equals raw split_line_item_*.

    Compared by platform: EKS split rows (EKSPod-EC2) and ECS-on-EC2 split rows
    (ECSTask-EC2). The view's Fargate group is the tasks' own billed cost, not
    split_line_item_* rows, so it is excluded from this comparison. Amortized,
    net and public-on-demand bases are all checked.
    """
    problems = _split_cost_problems(cid_conn)
    assert problems == [], "CID split cost reconciliation problems:\n" + "\n".join(problems)


def test_scad_cca_labelled_cost_reconciles_with_raw_tags(
    cid_conn: duckdb.DuckDBPyConnection,
) -> None:
    """AWS's container view finds resources by their Kubernetes labels."""
    assert _labelled_cost_problems(cid_conn) == []


#: Mapping current snake_case product-map keys to the camelCase spelling that is
#: the regression under test. All keys present in the fixture's CUR are listed.
_CAMEL_CASE_PRODUCT_KEYS: dict[str, str] = {
    "availability": "availability",
    "cache_engine": "cacheEngine",
    "capacitystatus": "capacitystatus",
    "current_generation": "currentGeneration",
    "database_edition": "databaseEdition",
    "database_engine": "databaseEngine",
    "deployment_option": "deploymentOption",
    "durability": "durability",
    "engine_code": "engineCode",
    "group": "group",
    "group_description": "groupDescription",
    "instance_type_family": "instanceTypeFamily",
    "license_model": "licenseModel",
    "memory": "memory",
    "operating_system": "operatingSystem",
    "physical_processor": "physicalProcessor",
    "pre_installed_sw": "preInstalledSw",
    "processor_architecture": "processorArchitecture",
    "processor_features": "processorFeatures",
    "product_name": "productName",
    "region": "regionCode",
    "servicename": "servicename",
    "storage": "storage",
    "storage_class": "storageClass",
    "storage_media": "storageMedia",
    "tenancy": "tenancy",
    "transfer_type": "transferType",
    "vcpu": "vcpu",
    "volume_api_name": "volumeApiName",
    "volume_type": "volumeType",
}


def _assert_caught(problems: list[str], *expected: str) -> None:
    """Assert the checks reported each expected problem, not just any problem."""
    for prefix in expected:
        assert any(problem.startswith(prefix) for problem in problems), (
            f"regression not caught: no problem starts with {prefix!r} in {problems}"
        )


def _mutated_connection(cid_run: CidRun, select_sql: str) -> duckdb.DuckDBPyConnection:
    """Build a CID connection whose ``cur2`` view mutates the raw CUR rows."""
    return build_connection(cid_run.parquet_paths, end=cid_run.end, cur2_select=select_sql)


def test_sensitivity_camel_case_product_map_keys(
    cid_run: CidRun,
) -> None:
    """Renaming product-map keys to camelCase must fail the health checks."""
    case_clauses = " ".join(
        f"WHEN '{snake}' THEN '{camel}'"
        for snake, camel in sorted(_CAMEL_CASE_PRODUCT_KEYS.items())
    )
    select_sql = f"""
        SELECT * REPLACE (
          map_from_entries(
            list_transform(
              map_entries(product),
              lambda e: {{
                'key': CASE e.key {case_clauses} ELSE e.key END,
                'value': e.value
              }}
            )
          ) AS product
        )
        FROM raw_cur
    """
    conn = _mutated_connection(cid_run, select_sql)
    try:
        problems = _view_health_problems(conn)
    finally:
        conn.close()
    _assert_caught(problems, "summary_view.region", "summary_view.product_name")


def test_sensitivity_ekspod_operation_becomes_runinstances(
    cid_run: CidRun,
) -> None:
    """Replacing EKSPod-EC2 with RunInstances must fail split reconciliation."""
    select_sql = """
        SELECT * REPLACE (
          CASE
            WHEN line_item_operation = 'EKSPod-EC2' THEN 'RunInstances'
            ELSE line_item_operation
          END AS line_item_operation
        )
        FROM raw_cur
    """
    conn = _mutated_connection(cid_run, select_sql)
    try:
        problems = _split_cost_problems(conn)
    finally:
        conn.close()
    _assert_caught(problems, "raw CUR: no split cost rows for EKS")


def test_sensitivity_s3_volume_type_key_removed(
    cid_run: CidRun,
) -> None:
    """Removing S3 rows' product['volume_type'] must fail the column checks."""
    select_sql = """
        SELECT * REPLACE (
          CASE
            WHEN line_item_product_code = 'AmazonS3' THEN map_from_entries([
              {'key': 'availability', 'value': product['availability']},
              {'key': 'durability', 'value': product['durability']},
              {'key': 'product_name', 'value': product['product_name']},
              {'key': 'region', 'value': product['region']},
              {'key': 'servicename', 'value': product['servicename']},
              {'key': 'storage_class', 'value': product['storage_class']}
            ])
            ELSE product
          END AS product
        )
        FROM raw_cur
    """
    conn = _mutated_connection(cid_run, select_sql)
    try:
        problems = _view_health_problems(conn)
    finally:
        conn.close()
    _assert_caught(problems, "kpi_s3_storage_all.s3_standard_storage_cost")


def test_sensitivity_dynamodb_operations_reverted(
    cid_run: CidRun,
) -> None:
    """Reverting DynamoDB operations to CreateTable must fail the view checks."""
    select_sql = """
        SELECT * REPLACE (
          CASE
            WHEN line_item_product_code = 'AmazonDynamoDB'
             AND line_item_operation IN ('CommittedThroughput', 'PayPerRequestThroughput')
              THEN 'CreateTable'
            ELSE line_item_operation
          END AS line_item_operation
        )
        FROM raw_cur
    """
    conn = _mutated_connection(cid_run, select_sql)
    try:
        problems = _view_health_problems(conn)
    finally:
        conn.close()
    _assert_caught(problems, "kpi_instance_all.dynamodb_all_cost")


def test_sensitivity_tag_names_not_normalized(cid_run: CidRun) -> None:
    """Keeping a tag key verbatim in resource_tags must fail the label check.

    AWS's container view reads ``user_app_kubernetes_io_name``; a verbatim
    ``user_app.kubernetes.io/name`` drops the labelled load balancer from it.
    """
    select_sql = """
        SELECT * REPLACE (
          map_from_entries(
            list_transform(
              map_entries(resource_tags),
              lambda e: {
                'key': replace(e.key, 'user_app_kubernetes_io_', 'user_app.kubernetes.io/'),
                'value': e.value
              }
            )
          ) AS resource_tags
        )
        FROM raw_cur
    """
    conn = _mutated_connection(cid_run, select_sql)
    try:
        problems = _labelled_cost_problems(conn)
    finally:
        conn.close()
    _assert_caught(problems, "labelled cost")
