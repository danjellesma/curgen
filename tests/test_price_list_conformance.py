"""CUR 2.0 Usage rows use the names in AWS's real Price List offers.

Runs one short, broad scenario covering every supported service variant and checks
each distinct Usage row's usage type, operation, pricing unit and product family
against the AWS Price List fixture built by ``scripts/build_price_list_names.py``.

Blank offer fields say nothing and skip their comparison: the operation check is
skipped when any entry has a blank operation, and likewise the product-family check
is skipped when any entry has an empty product-family string. Documented exceptions:
EBS io2 storage accepts the GB-Mo / GB-month unit spellings; S3 Deep Archive has no
priced storage row in the offer; EC2 BoxUsage uses the pattern plus the local EC2
pricing snapshot; and AmazonRDS RDS:ChargedBackupUsage accepts operation
``Not Applicable`` from real CUR rows (the unit, family and servicecode checks still
apply, and the operation is not used to narrow family candidates).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "aws_price_list_names.json"
PRICING_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"

ACCOUNT_A = "123456789012"
ACCOUNT_B = "210987654321"


def _s3_class_events() -> list[dict[str, Any]]:
    """Retrieval, early deletion, monitoring and a lifecycle transition into every class."""
    cold = {
        "sia": {"storage_class": "STANDARD_IA"},
        "zia": {"storage_class": "ONEZONE_IA"},
        "gir": {"storage_class": "GLACIER_IR"},
        "glacier": {"storage_class": "GLACIER"},
        "glacier-bulk": {"storage_class": "GLACIER", "retrieval_speed": "bulk"},
    }
    events: list[dict[str, Any]] = [
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_gb": 100,
            "retrieval_gb": 50,
            "tags": {"read": "cold", "class": name},
            **settings,
        }
        for name, settings in cold.items()
    ]
    events.append(
        {"hour": 24, "action": "delete_s3_buckets", "count": len(cold), "selector": "tag:read=cold"}
    )
    events.append(
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "INTELLIGENT_TIERING",
            "storage_gb": 100,
            "object_count": 10_000,
            "access_tiers": {
                "frequent": 0.2,
                "infrequent": 0.2,
                "archive_instant": 0.2,
                "archive": 0.2,
                "deep_archive": 0.2,
            },
        }
    )
    # DEEP_ARCHIVE is left out: its storage has no price. tests/test_s3_storage_classes.py
    # covers the names of a transition into it.
    for target in ("STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER_IR", "GLACIER"):
        events += [
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "count": 1,
                "storage_gb": 100,
                "object_count": 10_000,
                "tags": {"moves-to": target},
            },
            {
                "hour": 24,
                "action": "transition_s3_buckets",
                "count": 1,
                "selector": f"tag:moves-to={target}",
                "storage_class": target,
            },
        ]
    return events


def _scenario_dict() -> dict[str, Any]:
    """The conforming scenario: every modeled service variant, one run."""
    events: list[dict[str, Any]] = [
        # EC2. Account B's t3.large is a stopped baseline traffic target, not launched here.
        {
            "hour": 0,
            "action": "launch_instances",
            "count": 1,
            "instance_type": "m5.large",
            "availability_zone": "us-east-1a",
            "tags": {"role": "web"},
        },
        {
            "hour": 0,
            "action": "launch_instances",
            "count": 1,
            "instance_type": "c5.xlarge",
            "availability_zone": "us-east-1b",
            "tags": {"role": "db"},
        },
        # EBS volumes, one per volume type.
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "gp2",
            "size_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "gp3",
            "size_gb": 100,
            "iops": 6000,
            "throughput": 200,
        },
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "io1",
            "size_gb": 100,
            "iops": 5000,
        },
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "io2",
            "size_gb": 100,
            "iops": 5000,
        },
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "st1",
            "size_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_volumes",
            "count": 1,
            "volume_type": "sc1",
            "size_gb": 100,
        },
        # ELB: application, network and gateway. Classic ELB is not supported by
        # this repo's lb types, so it cannot be exercised here.
        {
            "hour": 0,
            "action": "create_load_balancers",
            "count": 1,
            "lb_type": "application",
            "scheme": "internal",
            "lcu_hours": 2.0,
        },
        {
            "hour": 0,
            "action": "create_load_balancers",
            "count": 1,
            "lb_type": "network",
            "scheme": "internal",
            "lcu_hours": 2.0,
        },
        {
            "hour": 0,
            "action": "create_load_balancers",
            "count": 1,
            "lb_type": "gateway",
            "scheme": "internal",
            "lcu_hours": 2.0,
        },
        # Lambda.
        {
            "hour": 0,
            "action": "create_functions",
            "count": 1,
            "memory_mb": 512,
            "runtime": "python3.12",
            "invocations_per_hour": 1000,
            "avg_duration_ms": 100,
        },
        # DynamoDB provisioned and on-demand.
        {
            "hour": 0,
            "action": "create_tables",
            "count": 1,
            "billing_mode": "PROVISIONED",
            "rcu": 10,
            "wcu": 20,
            "storage_gb": 50,
        },
        {
            "hour": 0,
            "action": "create_tables",
            "count": 1,
            "billing_mode": "PAY_PER_REQUEST",
            "rcu": 100,
            "wcu": 100,
            "storage_gb": 50,
        },
        {
            "hour": 0,
            "action": "create_tables",
            "count": 1,
            "billing_mode": "PROVISIONED",
            "table_class": "STANDARD_IA",
            "rcu": 10,
            "wcu": 20,
            "storage_gb": 50,
        },
        {
            "hour": 0,
            "action": "create_tables",
            "count": 1,
            "billing_mode": "PAY_PER_REQUEST",
            "table_class": "STANDARD_IA",
            "rcu": 100,
            "wcu": 100,
            "storage_gb": 50,
        },
        # RDS: mysql/postgres/mariadb engines, gp3/io1 storage, single/multi-AZ.
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "mysql",
            "allocated_storage": 100,
            "storage_type": "gp3",
            "iops": 4000,
            "multi_az": False,
        },
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "mysql",
            "allocated_storage": 100,
            "storage_type": "gp3",
            "iops": 4000,
            "multi_az": True,
        },
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "postgres",
            "allocated_storage": 100,
            "storage_type": "io1",
            "iops": 4000,
            "multi_az": False,
        },
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "postgres",
            "allocated_storage": 100,
            "storage_type": "io1",
            "iops": 4000,
            "multi_az": True,
        },
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "mariadb",
            "allocated_storage": 100,
            "storage_type": "gp3",
            "iops": 4000,
            "multi_az": False,
        },
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.r6g.xlarge",
            "engine": "mariadb",
            "allocated_storage": 100,
            "storage_type": "io1",
            "iops": 4000,
            "multi_az": True,
        },
        # ElastiCache redis and memcached.
        {
            "hour": 0,
            "action": "create_elasticache_clusters",
            "count": 1,
            "engine": "redis",
            "node_type": "cache.r6g.large",
            "num_cache_nodes": 2,
        },
        {
            "hour": 0,
            "action": "create_elasticache_clusters",
            "count": 1,
            "engine": "memcached",
            "node_type": "cache.r6g.large",
            "num_cache_nodes": 2,
        },
        # OpenSearch.
        {
            "hour": 0,
            "action": "create_opensearch_domains",
            "count": 1,
            "instance_type": "m5.large.search",
            "instance_count": 2,
            "ebs_volume_type": "gp3",
            "ebs_volume_size": 100,
            "engine_version": "OpenSearch_2.11",
        },
        # Redshift.
        {
            "hour": 0,
            "action": "create_redshift_clusters",
            "count": 1,
            "node_type": "ra3.4xlarge",
            "number_of_nodes": 2,
        },
        # SageMaker: every use of an ML instance.
        {"hour": 0, "action": "create_sagemaker_endpoints", "instance_type": "ml.m5.xlarge"},
        {"hour": 0, "action": "create_sagemaker_notebooks", "instance_type": "ml.t3.medium"},
        *(
            {
                "hour": 0,
                "action": "create_sagemaker_jobs",
                "job_type": job_type,
                "instance_type": "ml.m5.xlarge",
                "duration_hours": 1,
            }
            for job_type in ("training", "processing", "transform")
        ),
        # S3. DEEP_ARCHIVE is deliberately omitted: AWS has no priced storage row for it.
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "STANDARD",
            "storage_gb": 100,
            "data_transfer_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "STANDARD_IA",
            "storage_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "ONEZONE_IA",
            "storage_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "GLACIER",
            "storage_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "GLACIER_IR",
            "storage_gb": 100,
        },
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "count": 1,
            "storage_class": "INTELLIGENT_TIERING",
            "storage_gb": 100,
        },
        *_s3_class_events(),
        # SQS standard and FIFO.
        {
            "hour": 0,
            "action": "create_sqs_queues",
            "count": 1,
            "fifo_queue": False,
            "monthly_requests": 1_000_000,
        },
        {
            "hour": 0,
            "action": "create_sqs_queues",
            "count": 1,
            "fifo_queue": True,
            "monthly_requests": 1_000_000,
        },
        # SNS standard and FIFO.
        {
            "hour": 0,
            "action": "create_sns_topics",
            "count": 1,
            "fifo_topic": False,
            "monthly_notifications": 1_000_000,
        },
        {
            "hour": 0,
            "action": "create_sns_topics",
            "count": 1,
            "fifo_topic": True,
            "monthly_notifications": 1_000_000,
        },
        # CloudWatch Logs.
        {
            "hour": 0,
            "action": "create_log_groups",
            "count": 1,
            "stored_bytes": 50 * 1024**3,
            "ingested_bytes_per_month": 10 * 1024**3,
            "retention_days": 30,
        },
        # KMS symmetric and asymmetric.
        {
            "hour": 0,
            "action": "create_kms_keys",
            "count": 1,
            "key_spec": "SYMMETRIC_DEFAULT",
            "monthly_requests": 100_000,
        },
        {
            "hour": 0,
            "action": "create_kms_keys",
            "count": 1,
            "key_spec": "RSA_2048",
            "monthly_requests": 100_000,
        },
        # Secrets Manager.
        {
            "hour": 0,
            "action": "create_secrets",
            "count": 1,
            "monthly_api_calls": 100_000,
        },
        # Athena queries and reserved capacity.
        {
            "hour": 0,
            "action": "create_athena_workgroups",
            "count": 1,
            "monthly_tb_scanned": 10,
        },
        {
            "hour": 0,
            "action": "create_athena_capacity_reservations",
            "count": 1,
            "dpus": 4,
        },
        # Glue jobs in both classes, a crawler and the Data Catalog.
        *(
            {
                "hour": 0,
                "action": "create_glue_jobs",
                "execution_class": execution_class,
                "run_every_hours": 1,
            }
            for execution_class in ("STANDARD", "FLEX")
        ),
        {"hour": 0, "action": "create_glue_crawlers", "run_every_hours": 1},
        {"hour": 0, "action": "create_glue_catalogs"},
        # API Gateway REST and HTTP.
        {
            "hour": 0,
            "action": "create_api_gateways",
            "count": 1,
            "api_type": "REST",
            "monthly_requests": 1_000_000,
        },
        {
            "hour": 0,
            "action": "create_api_gateways",
            "count": 1,
            "api_type": "HTTP",
            "monthly_requests": 1_000_000,
        },
        # ECS cluster at hour 0, dependents at hour 1.
        {
            "hour": 0,
            "action": "create_ecs_clusters",
            "count": 1,
            "cluster_name": "prod-ecs",
        },
        # EKS clusters at hour 0, node group at hour 1.
        {
            "hour": 0,
            "action": "create_eks_clusters",
            "count": 1,
            "cluster_name": "prod-eks",
        },
        {
            "hour": 0,
            "action": "create_eks_clusters",
            "count": 1,
            "cluster_name": "prod-eks-ext",
            "extended_support": True,
        },
        # NAT Gateway.
        {
            "hour": 0,
            "action": "create_nat_gateways",
            "count": 1,
            "data_transfer_gb": 100,
        },
        # Amazon VPC.
        {"hour": 0, "action": "create_public_ipv4_addresses", "address_status": "in_use"},
        {"hour": 0, "action": "create_public_ipv4_addresses", "address_status": "idle"},
        {"hour": 0, "action": "create_vpc_endpoints", "gb_per_hour": 10},
        {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "core"},
        {"hour": 0, "action": "create_transit_gateway_attachments", "gb_per_hour": 10},
        # ECS service and task.
        {
            "hour": 1,
            "action": "create_ecs_services",
            "count": 1,
            "cluster_name": "prod-ecs",
            "service_name": "web",
            "launch_type": "FARGATE",
            "cpu": "1024",
            "memory": "2048",
            "desired_size": 2,
        },
        {
            "hour": 1,
            "action": "run_ecs_tasks",
            "count": 1,
            "cluster_name": "prod-ecs",
            "launch_type": "FARGATE",
            "cpu": "512",
            "memory": "1024",
        },
        # EKS node group.
        {
            "hour": 1,
            "action": "create_eks_nodegroups",
            "count": 1,
            "cluster_name": "prod-eks",
            "instance_types": ["m5.large"],
            "desired_size": 2,
            "min_size": 1,
            "max_size": 4,
        },
    ]
    return {
        "scenario_name": "aws-price-list-conformance",
        "company": "test-company",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 48,
            "accounts": [
                {"id": ACCOUNT_A, "name": "account-a", "regions": ["us-east-1"]},
                {"id": ACCOUNT_B, "name": "account-b", "regions": ["us-west-2"]},
            ],
        },
        "demand": {"enabled": False},
        "baseline": {
            "resources": [
                {
                    "service": "ec2",
                    "account_id": ACCOUNT_B,
                    "count": 1,
                    "instance_type": "t3.large",
                    "state": "stopped",
                    "age_days": 30,
                    "tags": {"role": "replica"},
                }
            ]
        },
        "scripted_events": sorted(events, key=lambda event: event["hour"]),
        "traffic": {
            "inter_az": [
                {
                    "name": "web-db",
                    "from_selector": "tag:role=web",
                    "to_selector": "tag:role=db",
                    "gb_per_hour": 10,
                    "start_hour": 1,
                    "end_hour": 48,
                    "account_id": ACCOUNT_A,
                }
            ],
            "inter_region": [
                {
                    "name": "east-west",
                    "from_region": "us-east-1",
                    "to_region": "us-west-2",
                    "from_selector": "tag:role=web",
                    "to_selector": "tag:role=replica",
                    "gb_per_hour": 10,
                    "start_hour": 1,
                    "end_hour": 48,
                    "from_account_id": ACCOUNT_A,
                    "to_account_id": ACCOUNT_B,
                }
            ],
        },
    }


@pytest.fixture(scope="module")
def scenario_run(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[FluxDirector, list[dict[str, Any]]]:
    """Run the conformance scenario once for both tests in this module."""
    output_dir = tmp_path_factory.mktemp("price_list_conformance")
    scenario = ScenarioConfig.model_validate(_scenario_dict())
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.run()
    return director, read_cur2_table(output_dir).to_pylist()


def _template_match(template: str, usage_type: str) -> str | None:
    """Extract the ``{type}`` tail when ``template`` matches ``usage_type``."""
    if "{type}" not in template:
        return None
    prefix, suffix = template.split("{type}", 1)
    if len(usage_type) < len(prefix) + len(suffix):
        return None
    if not usage_type.startswith(prefix) or not usage_type.endswith(suffix):
        return None
    end = len(usage_type) - len(suffix) if suffix else len(usage_type)
    return usage_type[len(prefix) : end]


def _entries_from_patterns(
    service_data: dict[str, Any], usage_type: str
) -> list[tuple[str, str, str, str]]:
    entries: list[tuple[str, str, str, str]] = []
    for pattern in service_data["patterns"]:
        extracted = _template_match(pattern["template"], usage_type)
        if extracted is not None and extracted in pattern["instances"]:
            entries.extend(tuple(entry) for entry in pattern["entries"])
    return entries


def _has_usage_type(service_data: dict[str, Any], usage_type: str) -> bool:
    if usage_type in service_data["usage_types"]:
        return True
    return bool(_entries_from_patterns(service_data, usage_type))


def _lookup_entries(
    service_data: dict[str, Any], usage_type: str
) -> list[tuple[str, str, str, str]] | None:
    """Exact usage type first, then matching ``{type}`` patterns."""
    exact = service_data["usage_types"].get(usage_type)
    if exact is not None:
        return [tuple(entry) for entry in exact]
    entries: list[tuple[str, str, str, str]] = []
    for pattern in service_data["patterns"]:
        extracted = _template_match(pattern["template"], usage_type)
        if extracted is not None and extracted in pattern["instances"]:
            entries.extend(tuple(entry) for entry in pattern["entries"])
    return entries or None


def _is_uninformative_unit(unit: str) -> bool:
    return unit == "" or unit.lower() == "quantity"


def _unit_compatible(
    entry_unit: str,
    ours: str,
    servicecode: str,
    usage_type: str,
) -> bool:
    if _is_uninformative_unit(entry_unit):
        return True
    if (servicecode, usage_type) == ("AmazonEC2", "EBS:VolumeUsage.io2"):
        allowed = {"gb-mo", "gb-month"}
        if ours.lower() in allowed and entry_unit.lower() in allowed:
            return True
    return entry_unit.lower() == ours.lower()


def test_scenario_run_is_clean(
    scenario_run: tuple[FluxDirector, list[dict[str, Any]]],
) -> None:
    director, _rows = scenario_run
    assert director.pricing_loader.fallbacks == [], (
        f"Scenario run had pricing fallbacks: {director.pricing_loader.fallbacks!r}"
    )
    diagnostics = {
        "zero-match events": director.zero_match_events,
        "refused actions": director.refused_actions,
        "ignored fields": director.ignored_fields,
        "event warnings": director.event_warnings,
    }
    assert all(value == [] for value in diagnostics.values()), (
        f"Scenario run is not clean: {diagnostics}"
    )


def test_usage_rows_use_aws_price_list_names(
    scenario_run: tuple[FluxDirector, list[dict[str, Any]]],
) -> None:
    _director, rows = scenario_run
    usage_rows = [row for row in rows if row["line_item_line_item_type"] == "Usage"]
    distinct_rows = sorted(
        {
            (
                row["product_servicecode"],
                row["line_item_usage_type"],
                row["line_item_operation"],
                row["pricing_unit"],
                row["product_product_family"],
            )
            for row in usage_rows
        }
    )
    assert distinct_rows, "Scenario produced no CUR Usage rows"
    assert all(row["product_pricing_unit"] is None for row in usage_rows)

    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    services = fixture["services"]
    pricing = json.loads(PRICING_PATH.read_text(encoding="utf-8"))
    ec2_instance_types = pricing["services"]["ec2"]["us-east-1"]

    mismatches: list[str] = []
    for servicecode, usage_type, operation, unit, family in distinct_rows:
        # CloudFront uses global edge-geography names; Bedrock token usage types are
        # model-specific and out of scope for the us-east-1 service offer snapshot.
        if servicecode in {"AmazonCloudFront", "AmazonBedrock"}:
            continue

        label = f"{servicecode} {usage_type} (op={operation}, unit={unit}, family={family})"
        service_data = services.get(servicecode)
        entries: list[tuple[str, str, str, str]] | None

        if servicecode == "AmazonEC2" and usage_type.startswith("BoxUsage:"):
            # The local AmazonEC2.csv snapshot only has a filtered subset of instance
            # types, so assert only the pattern: the type must be in the bundled
            # pricing snapshot, and use the union of all BoxUsage pattern entries for
            # the other field checks (found even if the type is not in any pattern's
            # instances list).
            instance_type = usage_type[len("BoxUsage:") :]
            if instance_type not in ec2_instance_types:
                mismatches.append(
                    f"{label}: usage type mismatch - instance type {instance_type!r} is "
                    "not in pricing/aws_pricing.json services.ec2.us-east-1"
                )
                continue
            entries = []
            if service_data is not None:
                for pattern in service_data["patterns"]:
                    if pattern["template"] == "BoxUsage:{type}":
                        entries.extend(tuple(entry) for entry in pattern["entries"])
            if not entries:
                mismatches.append(
                    f"{label}: usage type mismatch - no BoxUsage:{{type}} pattern in fixture"
                )
                continue
        else:
            entries = None
            if service_data is not None:
                entries = _lookup_entries(service_data, usage_type)
            if entries is None:
                # AWS has no priced Deep Archive storage row; this is an agreed,
                # documented exception.
                if (servicecode, usage_type) == ("AmazonS3", "TimedStorage-GDA-ByteHrs"):
                    continue
                other_services = sorted(
                    other
                    for other, other_data in services.items()
                    if other != servicecode and _has_usage_type(other_data, usage_type)
                )
                if other_services:
                    mismatches.append(
                        f"{label}: usage type found under other service(s) "
                        f"{other_services} (product_servicecode mismatch)"
                    )
                else:
                    mismatches.append(f"{label}: usage type not found in AWS Price List fixture")
                continue

        # operations
        aws_operations = {entry[0] for entry in entries}
        operations_informative = bool(entries) and all(entry[0] != "" for entry in entries)
        operation_matched = False
        if operations_informative:
            operation_matched = operation in aws_operations
            if not operation_matched:
                if (servicecode, usage_type) == (
                    "AmazonRDS",
                    "RDS:ChargedBackupUsage",
                ) and operation == "Not Applicable":
                    # Documented operation exception: real CUR rows write "Not Applicable"
                    # for RDS charged backup usage while the price list lists
                    # CreateDBInstance* operations. Keep operation_matched false so the
                    # family candidates are not narrowed to a nonexistent operation.
                    pass
                else:
                    mismatches.append(
                        f"{label}: operation {operation!r} not in {sorted(aws_operations)}"
                    )

        # unit
        informative_units = [
            entry[1] for entry in entries if entry[1] != "" and entry[1].lower() != "quantity"
        ]
        if informative_units:
            allowed_units = {entry_unit.lower() for entry_unit in informative_units}
            if (servicecode, usage_type) == ("AmazonEC2", "EBS:VolumeUsage.io2"):
                # Agreed EBS io2 storage unit exception: AWS's offer says GB-month while
                # CURGen writes GB-Mo (or vice versa); both spellings are accepted.
                allowed_units.update({"gb-mo", "gb-month"})
            if unit.lower() not in allowed_units:
                mismatches.append(f"{label}: unit {unit!r} not in {sorted(allowed_units)}")

        # product family: narrow candidates by operation, then unit, when possible.
        candidates = list(entries)
        if operations_informative and operation_matched:
            candidates = [entry for entry in candidates if entry[0] == operation]
        if candidates:
            unit_candidates = [
                entry
                for entry in candidates
                if _unit_compatible(entry[1], unit, servicecode, usage_type)
            ]
            if unit_candidates:
                candidates = unit_candidates
        aws_families = {entry[2] for entry in candidates}
        families_informative = bool(entries) and all(entry[2] != "" for entry in entries)
        if families_informative and family not in aws_families:
            mismatches.append(f"{label}: family {family!r} not in {sorted(aws_families)}")

        # product_servicecode
        bad_services = sorted({entry[3] for entry in entries if entry[3] != servicecode})
        if bad_services:
            mismatches.append(
                f"{label}: entry serviceCode {bad_services} != product_servicecode {servicecode!r}"
            )

    assert not mismatches, "CURGen usage rows do not match AWS Price List names:\n" + "\n".join(
        mismatches
    )
