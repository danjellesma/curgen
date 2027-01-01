"""``pricing/aws_pricing.schema.json`` is the contract for externally produced pricing data.

The schema is what an exporter builds against, so it has to say exactly what
``PricingLoader`` reads -- no more (an exporter would source prices nobody uses) and no
less (a key CURGen reads but the schema omits would silently fall back). These tests pin
both directions statically, by parsing every ``_lookup``/``_traverse`` (per region) and
``_traverse_root`` (top-level, e.g. ``platform_premiums``) call in ``src/curgen/pricing.py``,
and cover the import gate in ``scripts/import_pricing.py``.
"""

from __future__ import annotations

import ast
import copy
import functools
import hashlib
import importlib.util
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PRICING_SOURCE = REPO_ROOT / "src" / "curgen" / "pricing.py"
ARTIFACT = REPO_ROOT / "pricing" / "aws_pricing.json"
#: The shipped data, parsed once. Copy before changing it.
BUNDLED: dict[str, Any] = json.loads(ARTIFACT.read_text())

# Marks the pricing snapshot tests, so they can be selected or skipped with -m.
pytestmark = pytest.mark.pricing_snapshot

_spec = importlib.util.spec_from_file_location(
    "curgen_import_pricing", REPO_ROOT / "scripts" / "import_pricing.py"
)
assert _spec is not None and _spec.loader is not None
import_pricing: ModuleType = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = import_pricing
_spec.loader.exec_module(import_pricing)

SCHEMA: dict[str, Any] = import_pricing.load_schema()
SERVICES = sorted(SCHEMA["properties"]["services"]["properties"])

# A path segment that is a variable in the source (an instance type, a volume type...).
VAR = None
Lookup = tuple[int, str, str, tuple[str | None, ...]]


def _code_lookups() -> list[Lookup]:
    """(line, method, service, path) for every pricing lookup with a literal service."""
    tree = ast.parse(PRICING_SOURCE.read_text())
    found: list[Lookup] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("_lookup", "_traverse", "_volume_tiers")
        ):
            continue
        service, _region, *path = node.args
        if any(isinstance(arg, ast.Starred) for arg in node.args):
            continue  # the generic helpers themselves
        segments = tuple(
            arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else VAR
            for arg in path
        )
        if node.func.attr == "_volume_tiers":
            segments = (*segments, VAR)  # it reads every tier under the path
        if isinstance(service, ast.Constant):
            found.append((node.lineno, node.func.attr, service.value, segments))
        else:
            # get_hourly_price(service, region, instance_type[, operating_system,
            # tenancy]): only ever called for ec2 (expansion.py, and the EKS
            # node-group fallback).
            assert node.func.attr == "_traverse" and segments == (VAR, "hourly_price"), (
                f"pricing.py:{node.lineno}: new lookup with a non-literal service; "
                "teach this test which services it serves"
            )
            found.append((node.lineno, node.func.attr, "ec2", segments))
    return found


LOOKUPS = _code_lookups()


def _root_lookups() -> list[tuple[int, tuple[str | None, ...]]]:
    """(line, path) for every lookup from the artifact root.

    ``_traverse_root`` reads the artifact's top-level keys, which are not all
    services: ``platform_premiums`` sits beside ``services`` and is not per
    region, so it is checked against the schema root rather than a region block.
    """
    tree = ast.parse(PRICING_SOURCE.read_text())
    found: list[tuple[int, tuple[str | None, ...]]] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_traverse_root"
        ):
            continue
        segments = tuple(
            arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else VAR
            for arg in node.args
        )
        found.append((node.lineno, segments))
    return found


ROOT_LOOKUPS = _root_lookups()


def _resolves(node: dict[str, Any], segments: tuple[str | None, ...], *, leaf: bool) -> bool:
    """Whether ``segments`` is a path the schema declares under ``node``."""
    if not segments:
        return not leaf or node.get("type") in ("number", "integer", "array")
    head, rest = segments[0], segments[1:]
    if head is VAR:
        candidates = [
            import_pricing.resolve(s, SCHEMA) for s in node.get("properties", {}).values()
        ]
        if isinstance(node.get("additionalProperties"), dict):
            candidates.append(import_pricing.resolve(node["additionalProperties"], SCHEMA))
    else:
        child = import_pricing.child_schema(node, head, SCHEMA)
        candidates = [child] if child is not None else []
    return any(_resolves(c, rest, leaf=leaf) for c in candidates)


def _schema_leaves(
    node: dict[str, Any], path: tuple[str | None, ...]
) -> Iterator[tuple[str | None, ...]]:
    """Every priced leaf the schema declares; map keys appear as VAR. Skips x-planned."""
    if node.get("x-planned"):
        return
    if node.get("type") in ("number", "integer"):
        yield path
        return
    for key, sub in node.get("properties", {}).items():
        yield from _schema_leaves(import_pricing.resolve(sub, SCHEMA), (*path, key))
    entry = node.get("additionalProperties")
    if isinstance(entry, dict):
        yield from _schema_leaves(import_pricing.resolve(entry, SCHEMA), (*path, VAR))


def _matches(lookup: tuple[str | None, ...], leaf: tuple[str | None, ...]) -> bool:
    return len(lookup) == len(leaf) and all(
        a is VAR or b is VAR or a == b for a, b in zip(lookup, leaf, strict=True)
    )


def test_schema_is_valid_json_schema() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


def test_bundled_artifact_uses_the_platform_premium_table() -> None:
    """Schema 2.4.0 stores one Linux rate per type; Windows moved to platform_premiums.

    JSON Schema tolerates the old per-entry ``platforms`` but ``PricingLoader`` never
    reads it, so an artifact that still carries it would silently bill Windows at the
    Linux rate. This is the one check that catches a missing re-import.
    """
    stragglers = [
        f"ec2.{region}.{instance_type}"
        for region, types in BUNDLED["services"]["ec2"].items()
        for instance_type, entry in types.items()
        if "platforms" in entry
    ]
    assert stragglers == [], (
        f"{len(stragglers)} ec2 entries still carry the removed `platforms` object; re-import "
        f"the schema-2.4.0 artifact (first: {stragglers[:3]})"
    )
    assert BUNDLED.get("platform_premiums", {}).get("ec2"), (
        "the bundled artifact carries no platform_premiums; re-import the schema-2.4.0 artifact"
    )


def test_lookups_were_found() -> None:
    planned = {
        s
        for s, prop in SCHEMA["properties"]["services"]["properties"].items()
        if prop.get("x-planned")
    }
    assert {service for _, _, service, _ in LOOKUPS} == set(SERVICES) - planned


@pytest.mark.parametrize("lookup", LOOKUPS, ids=[f"pricing.py:{lk[0]}" for lk in LOOKUPS])
def test_every_lookup_is_declared_in_the_schema(lookup: Lookup) -> None:
    line, method, service, segments = lookup
    block = import_pricing.region_block_schema(service, SCHEMA)
    assert _resolves(block, segments, leaf=method == "_lookup"), (
        f"pricing.py:{line} reads {service}.<region>.{'.'.join(s or '<var>' for s in segments)}, "
        "which pricing/aws_pricing.schema.json does not declare"
    )


@pytest.mark.parametrize(
    "lookup", ROOT_LOOKUPS, ids=[f"pricing.py:{line}" for line, _ in ROOT_LOOKUPS]
)
def test_every_top_level_lookup_is_declared_in_the_schema(
    lookup: tuple[int, tuple[str | None, ...]],
) -> None:
    line, segments = lookup
    assert _resolves(SCHEMA, segments, leaf=True), (
        f"pricing.py:{line} reads {'.'.join(s or '<var>' for s in segments)} from the artifact "
        "root, which pricing/aws_pricing.schema.json does not declare"
    )


def test_every_global_schema_leaf_is_read_by_the_loader() -> None:
    """Every leaf under the top-level ``global`` block must be read by a root lookup."""
    block = import_pricing.global_block_schema(SCHEMA)
    reads = [segments[1:] for _, segments in ROOT_LOOKUPS if segments and segments[0] == "global"]
    unread = [
        ".".join(s or "<key>" for s in leaf)
        for leaf in _schema_leaves(block, ())
        if not any(_matches(lookup, leaf) for lookup in reads)
    ]
    assert unread == [], (
        f"global: schema asks exporters for keys PricingLoader never reads: {unread}. "
        "Remove them, or mark the subtree x-planned if CURGen will read it soon."
    )


def test_every_data_transfer_schema_leaf_is_read_by_the_loader() -> None:
    block = import_pricing.resolve(SCHEMA["properties"]["data_transfer"], SCHEMA)
    reads = [segments[1:] for _, segments in ROOT_LOOKUPS if segments[0] == "data_transfer"]
    unread = [
        leaf
        for leaf in _schema_leaves(block, ())
        if not any(_matches(lookup, leaf) for lookup in reads)
    ]
    assert unread == []


@pytest.mark.parametrize("service", SERVICES)
def test_every_schema_leaf_is_read_by_the_loader(service: str) -> None:
    block = import_pricing.region_block_schema(service, SCHEMA)
    reads = [segments for _, _, svc, segments in LOOKUPS if svc == service]
    unread = [
        ".".join(s or "<key>" for s in leaf)
        for leaf in _schema_leaves(block, ())
        if not any(_matches(lookup, leaf) for lookup in reads)
    ]
    assert unread == [], (
        f"{service}: schema asks exporters for keys PricingLoader never reads: {unread}. "
        "Remove them, or mark the subtree x-planned if CURGen will read it soon."
    )


# --------------------------------------------------------------------------- import gate


def test_deliberate_omissions_are_recorded_in_provenance() -> None:
    """Known data gaps stay visible in provenance instead of becoming fake prices."""
    omitted = set(BUNDLED["provenance"]["omitted"])
    assert {
        "s3.*.storage.DEEP_ARCHIVE.per_gb_month",
        "ecs.*.fargate_spot.*",
        "sns.us-gov-east-1.publish.fifo_per_million",
        "sns.us-gov-west-1.publish.fifo_per_million",
        "rds.*.sqlserver-ee.db.m7i.2xlarge.*",
    } <= omitted


#: Regions and map entries the small artifact keeps. Everything else is the bundled data.
SMALL_REGIONS = ("us-east-1", "eu-west-1", "eu-west-2")
SMALL_TYPES = {"m5.large", "m5.xlarge", "db.r5.large", "db.r5.xlarge"}


def _small_artifact() -> dict[str, Any]:
    """A fresh copy of the bundled artifact cut to three regions and a few instance types.

    It keeps the real provenance, services and key layout, so it passes the whole gate. The
    full artifact takes seconds to validate; only the tests that are about it use it.
    """
    return copy.deepcopy(_cut_artifact())


@functools.cache
def _cut_artifact() -> dict[str, Any]:
    """The cut itself, made once because copying the whole artifact is the slow part."""
    data = copy.deepcopy(BUNDLED)
    services = data["services"]
    for service, regions in services.items():
        services[service] = {region: regions[region] for region in SMALL_REGIONS}
    for region in SMALL_REGIONS:
        services["ec2"][region] = _keep_small(services["ec2"][region])
        services["rds"][region] = {
            key: _keep_small(value) if isinstance(value, dict) and "db.r5.large" in value else value
            for key, value in services["rds"][region].items()
        }
    for by_tenancy in data["platform_premiums"]["ec2"].values():
        for tenancy, types in by_tenancy.items():
            by_tenancy[tenancy] = _keep_small(types)
    return data


def _keep_small(types: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in types.items() if name in SMALL_TYPES}


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    return path


def _validate(tmp_path: Path, data: dict[str, Any], *, denylist: Path | None = None) -> list[str]:
    """Every error the gate (without scenarios) finds, against an unmodified small artifact."""
    current = _write(tmp_path / "current" / "aws_pricing.json", _small_artifact())
    candidate = _write(tmp_path / "candidate" / "aws_pricing.json", data)
    report = import_pricing.validate(
        candidate, denylist=denylist, run_scenarios=False, current_path=current
    )
    errors: list[str] = report.errors
    return errors


def _only_error(tmp_path: Path, data: dict[str, Any], *, denylist: Path | None = None) -> str:
    """The gate's single error, so a rejection cannot pass for an unrelated reason."""
    (error,) = _validate(tmp_path, data, denylist=denylist)
    return error


def test_import_accepts_the_bundled_artifact() -> None:
    """The shipped data passes its own gate, schema and completeness included."""
    report = import_pricing.validate(ARTIFACT, denylist=None, run_scenarios=False)
    assert report.errors == []


def test_import_accepts_an_unchanged_small_artifact(tmp_path: Path) -> None:
    """The base the rejection tests below each break in one place."""
    assert _validate(tmp_path, _small_artifact()) == []


#: us-east-1 rates for the x-planned keys, in the layout the schema asks the exporter for.
PLANNED_AURORA: dict[str, Any] = {
    "instances": {
        "db.r7g.2xlarge": {"hourly_price": 1.106, "io_optimized_hourly_price": 1.438},
        "db.r4.2xlarge": {"hourly_price": 1.16},
    },
    "serverless_v2_per_acu_hour": 0.12,
    "serverless_v2_io_optimized_per_acu_hour": 0.16,
    "storage_per_gb_month": 0.1,
    "io_optimized_storage_per_gb_month": 0.225,
    "io_requests_per_million": 0.2,
    "backup_per_gb_month": 0.021,
}
PLANNED_VPC: dict[str, Any] = {
    "public_ipv4": {"in_use_hourly_price": 0.005, "idle_hourly_price": 0.005},
    "interface_endpoint": {
        "hourly_price": 0.01,
        "data_processing_per_gb": 0.01,
        "data_processing_per_gb_above": {"1048576": 0.006, "5242880": 0.004},
    },
    "transit_gateway": {"attachment_hourly_price": 0.05, "data_processing_per_gb": 0.02},
}

PLANNED_S3: dict[str, Any] = {
    "retrieval": {
        "STANDARD_IA": {"per_gb": 0.01},
        "ONEZONE_IA": {"per_gb": 0.01},
        "GLACIER_IR": {"per_gb": 0.03},
        "GLACIER": {"standard_per_gb": 0.01},
    },
    "early_delete": {
        "STANDARD_IA": 0.0125,
        "ONEZONE_IA": 0.01,
        "GLACIER_IR": 0.004,
        "GLACIER": 0.0036,
    },
    "intelligent_tiering": {
        "infrequent_access_per_gb_month": 0.0125,
        "archive_instant_access_per_gb_month": 0.004,
        "archive_access_per_gb_month": 0.0036,
        "deep_archive_access_per_gb_month": 0.00099,
        "monitoring_per_1000_objects": 0.0025,
    },
    "lifecycle_transition": {
        "STANDARD_IA": 0.01,
        "ONEZONE_IA": 0.01,
        "INTELLIGENT_TIERING": 0.01,
        "GLACIER_IR": 0.02,
        "GLACIER": 0.03,
        "DEEP_ARCHIVE": 0.05,
    },
}
PLANNED_ATHENA: dict[str, Any] = {"data_scanned_per_tb": 5.0, "capacity_per_dpu_hour": 0.3}
PLANNED_GLUE: dict[str, Any] = {
    "etl_per_dpu_hour": 0.44,
    "etl_flex_per_dpu_hour": 0.29,
    "crawler_per_dpu_hour": 0.44,
    "catalog": {"storage_per_100000_objects_month": 1.0, "requests_per_million": 1.0},
}
PLANNED_SAGEMAKER: dict[str, Any] = {
    "ml.m5.xlarge": {"hourly_price": 0.23},
    "ml.t3.medium": {"inference_hourly_price": 0.04992, "notebook_hourly_price": 0.05},
}
#: ``(service, offer code, block)`` for each service the exporter has yet to deliver.
PLANNED_SERVICES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("athena", "AmazonAthena", PLANNED_ATHENA),
    ("glue", "AWSGlue", PLANNED_GLUE),
    ("sagemaker", "AmazonSageMaker", PLANNED_SAGEMAKER),
    ("vpc", "AmazonVPC", PLANNED_VPC),
)


def _planned_artifact() -> dict[str, Any]:
    """The small artifact plus a first delivery of every planned key it does not have yet."""
    data = _small_artifact()
    for service, offer, block in PLANNED_SERVICES:
        if service in data["services"]:
            continue
        data["services"][service] = {r: copy.deepcopy(block) for r in SMALL_REGIONS}
        data["provenance"]["exported_services"].append(service)
        data["provenance"]["offers"][offer] = "2026-12-14"
    for region in data["services"]["rds"].values():
        region.setdefault("aurora", copy.deepcopy(PLANNED_AURORA))
    for region in data["services"]["s3"].values():
        for key, block in PLANNED_S3.items():
            region.setdefault(key, copy.deepcopy(block))
        region["storage"]["STANDARD"].setdefault(
            "per_gb_month_above", {"51200": 0.022, "512000": 0.021}
        )
    return data


def test_import_accepts_a_first_delivery_of_the_planned_keys(tmp_path: Path) -> None:
    assert _validate(tmp_path, _planned_artifact()) == []


@pytest.mark.parametrize(
    ("block", "key", "path"),
    [
        (("rds", "aurora"), "io_requests_per_million", "rds.us-east-1.aurora"),
        (("vpc", "transit_gateway"), "attachment_hourly_price", "vpc.us-east-1.transit_gateway"),
        (("s3", "retrieval"), "GLACIER_IR", "s3.us-east-1.retrieval"),
        (("glue", "catalog"), "requests_per_million", "glue.us-east-1.catalog"),
    ],
)
def test_import_rejects_an_incomplete_delivery_of_the_planned_keys(
    tmp_path: Path, block: tuple[str, str], key: str, path: str
) -> None:
    data = _planned_artifact()
    service, name = block
    del data["services"][service]["us-east-1"][name][key]
    assert f"{path}.{key}" in _only_error(tmp_path, data)


def _orphan_premium(data: dict[str, Any]) -> None:
    data["platform_premiums"]["ec2"]["Windows"]["Shared"]["z99.mega"] = 1.5


def _underived_premium(data: dict[str, Any]) -> None:
    data["provenance"]["derived"].remove("platform_premiums.ec2.*.*.*")


def _unaccounted_service(data: dict[str, Any]) -> None:
    data["provenance"]["exported_services"].remove("kms")


def _twice_accounted_service(data: dict[str, Any]) -> None:
    data["provenance"]["preserved_services"] = ["kms"]


def _undated_offer(data: dict[str, Any]) -> None:
    del data["provenance"]["offers"]["AWSDataTransfer"]


@pytest.mark.parametrize(
    ("breakage", "message"),
    [
        (_orphan_premium, "no Linux/Shared rate in services.ec2: ['z99.mega']"),
        (_underived_premium, "provenance.derived must list platform_premiums"),
        (_unaccounted_service, "unaccounted ['kms']"),
        (_twice_accounted_service, "both exported and preserved: ['kms']"),
        (_undated_offer, "s3's offer(s) ['AWSDataTransfer']"),
    ],
)
def test_import_rejects_an_inconsistent_artifact(
    tmp_path: Path, breakage: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _small_artifact()
    breakage(data)
    assert message in _only_error(tmp_path, data)


def test_import_rejects_missing_key_not_listed_as_omitted(tmp_path: Path) -> None:
    """Both guards fire: the key is required, and it is a price the current file has."""
    data = _small_artifact()
    del data["services"]["natgateway"]["us-east-1"]["data_processing_per_gb"]
    incomplete, removed = _validate(tmp_path, data)
    assert "natgateway.us-east-1.data_processing_per_gb" in incomplete
    assert "1 price(s) removed" in removed


def test_import_accepts_missing_subtree_when_every_leaf_is_omitted(tmp_path: Path) -> None:
    data = _small_artifact()
    for region in data["services"]["dynamodb"].values():
        del region["on_demand"]
    data["provenance"]["omitted"].append("dynamodb.*.on_demand.*")
    assert _validate(tmp_path, data) == []


def test_import_requires_provenance_from_2_1(tmp_path: Path) -> None:
    data = _small_artifact()
    del data["provenance"]
    assert "schema: <root>: 'provenance' is a required property" in _validate(tmp_path, data)


@pytest.mark.parametrize(
    "notes",
    [
        "built from instance_pricing.csv",
        "cached at /home/someone/cache",
        r"saved to C:\\Users\\someone",
        "exported by SecretProject",
    ],
)
def test_import_rejects_forbidden_content(tmp_path: Path, notes: str) -> None:
    """Local paths, internal file names, and anything on the denylist, in any case."""
    denylist = tmp_path / "denylist"
    denylist.write_text("secretproject\n")
    data = _small_artifact()
    data["provenance"]["curation_notes"] = notes
    assert "forbidden content" in _only_error(tmp_path, data, denylist=denylist)


@pytest.mark.parametrize("glob", ["ec2.*", "ec2.*.*", "rds.us-east-1.*"])
def test_import_rejects_globs_that_cover_a_whole_region_block(tmp_path: Path, glob: str) -> None:
    data = _small_artifact()
    data["provenance"]["omitted"].append(glob)
    assert "schema: provenance.omitted" in _only_error(tmp_path, data)


def test_import_rejects_a_dropped_service_region_or_global_key(tmp_path: Path) -> None:
    """Even when provenance explains every price that went with it."""
    data = _small_artifact()
    del data["services"]["kms"]["eu-west-1"]
    data["global"].pop(next(iter(data["global"])))
    del data["services"]["secretsmanager"]
    data["provenance"]["exported_services"].remove("secretsmanager")
    errors = _validate(tmp_path, data)
    assert "kms: regions dropped: ['eu-west-1']" in errors
    assert "service dropped: secretsmanager" in errors
    assert any(e.startswith("global: keys dropped:") for e in errors)


def test_import_rejects_a_removed_price_until_it_is_accepted(tmp_path: Path) -> None:
    """A removal inside a service and region that both survive."""
    data = _small_artifact()
    for region in ("eu-west-1", "eu-west-2"):
        del data["services"]["rds"][region]["mysql"]["db.r5.large"]
    error = _only_error(tmp_path, data)
    assert "2 price(s) removed" in error
    assert "'rds.*.mysql.db.r5.large.hourly_price' (2)" in error
    data["provenance"]["omitted"].append("rds.*.mysql.db.r5.large.*")
    assert _validate(tmp_path, data) == []


def test_import_rejects_a_large_price_move(tmp_path: Path) -> None:
    data = _small_artifact()
    data["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"] *= 2
    data["services"]["ec2"]["us-east-1"]["m5.xlarge"]["hourly_price"] *= 1.05
    data["data_transfer"]["regional_per_gb"] *= 3
    error = _only_error(tmp_path, data)
    assert "2 price(s) moved by more than 10%" in error
    assert "'ec2.*.m5.large.hourly_price'" in error
    assert "'data_transfer.regional_per_gb'" in error


def test_import_rejects_out_of_bounds_price(tmp_path: Path) -> None:
    data = _small_artifact()
    data["services"]["natgateway"]["us-east-1"]["hourly_price"] = 0
    assert any(
        e.startswith("schema: services.natgateway.us-east-1.hourly_price")
        for e in _validate(tmp_path, data)
    )


def test_import_rejects_a_file_that_is_not_json(tmp_path: Path) -> None:
    path = tmp_path / "aws_pricing.json"
    path.write_text("{")
    report = import_pricing.validate(path, denylist=None, run_scenarios=False)
    assert len(report.errors) == 1
    assert "not valid JSON" in report.errors[0]


# --------------------------------------------------------------------------- the import itself


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for ``pricing/aws_pricing.json``, which ``main`` copies over."""
    path = _write(tmp_path / "pricing" / "aws_pricing.json", _small_artifact())
    monkeypatch.setattr(import_pricing, "TARGET_PATH", path)
    # ``validate`` bound the real path as its default when the module loaded.
    monkeypatch.setitem(import_pricing.validate.__kwdefaults__, "current_path", path)
    return path


def _handoff(root: Path, data: dict[str, Any], **manifest: str) -> Path:
    """A delivery directory whose manifest describes ``data``, before ``manifest`` overrides."""
    artifact = _write(root / "aws_pricing.json", data)
    described = {
        "schema_version": data["version"],
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        "exporter_commit": "abc123",
        "data_snapshot": "2026-12-17T0008Z",
        **manifest,
    }
    (root / "manifest.json").write_text(json.dumps(described))
    return root


def _import(handoff: Path, *options: str) -> int:
    argv = [str(handoff), "--skip-scenarios", "--denylist", "/nonexistent", *options]
    code: int = import_pricing.main(argv)
    return code


def _changed_artifact() -> dict[str, Any]:
    """A delivery that needs no sign-off, but differs from the current file."""
    data = _small_artifact()
    data["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"] *= 1.05
    return data


def test_import_copies_the_artifact_and_locks_it(tmp_path: Path, target: Path) -> None:
    handoff = _handoff(tmp_path / "handoff", _changed_artifact())
    assert _import(handoff) == 0
    assert target.read_bytes() == (handoff / "aws_pricing.json").read_bytes()
    entry = json.loads((target.parent / "pricing.lock.json").read_text())["aws_pricing"]
    assert entry["files"] == {"aws_pricing.json": hashlib.sha256(target.read_bytes()).hexdigest()}
    assert entry["exporter_commit"] == "abc123"
    assert entry["accepted_changes"] == {}


@pytest.mark.parametrize(
    ("manifest", "options", "code"),
    [
        pytest.param({}, ["--check-only"], 0, id="check-only"),
        pytest.param({"sha256": "0" * 64}, [], 1, id="wrong-sha256"),
        pytest.param({"schema_version": "0.0.1"}, [], 1, id="wrong-schema-version"),
        pytest.param({"exporter_commit": "abc-dirty"}, [], 1, id="uncommitted-exporter"),
    ],
)
def test_import_leaves_pricing_untouched(
    tmp_path: Path, target: Path, manifest: dict[str, str], options: list[str], code: int
) -> None:
    before = target.read_bytes()
    assert (
        _import(_handoff(tmp_path / "handoff", _changed_artifact(), **manifest), *options) == code
    )
    assert target.read_bytes() == before
    assert [path.name for path in target.parent.iterdir()] == ["aws_pricing.json"]


def test_import_records_what_the_maintainer_signed_off(tmp_path: Path, target: Path) -> None:
    """A 2x move is refused, then accepted by name and written to the lock file."""
    data = _small_artifact()
    data["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"] *= 2
    handoff = _handoff(tmp_path / "handoff", data)
    before = target.read_bytes()
    assert _import(handoff) == 1
    assert target.read_bytes() == before
    assert _import(handoff, "--allow-price-change", "ec2.*.m5.large.*") == 0
    entry = json.loads((target.parent / "pricing.lock.json").read_text())["aws_pricing"]
    assert entry["accepted_changes"] == {"price_change": ["ec2.*.m5.large.*"]}


def test_import_without_an_artifact_is_a_usage_error(tmp_path: Path, target: Path) -> None:
    before = target.read_bytes()
    assert _import(tmp_path / "absent") == 2
    assert target.read_bytes() == before


# --------------------------------------------------------------------------- scenario fallbacks


def test_fallback_comparison_covers_every_scenario_but_the_10k_scale_runs() -> None:
    paths = {
        p.relative_to(REPO_ROOT / "scenarios").as_posix() for p in import_pricing.scenario_paths()
    }
    assert {"teaching/baseline_example.yaml", "scale/large_multi_service.yaml"} <= paths
    assert {"archetypes/mid_size_saas.yaml", "scale/1k_resources.yaml"} <= paths
    assert not any(p.startswith("presets/") or "10k" in p or "50k" in p for p in paths)


@pytest.mark.slow
@pytest.mark.usefixtures("target")
def test_import_rejects_exported_service_that_still_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A class a scenario uses is missing: the gate must reject the fallback unless omitted.

    The gate runs each scenario through the real CLI against both artifacts, so one tiny
    scenario stands in for the bundled set (the test above checks which ones it selects).
    """
    scenario = tmp_path / "one_database.yaml"
    scenario.write_text(
        json.dumps(
            {
                "company": "Test Corp",
                "seed": 1,
                "simulation": {
                    "start_date": "2024-01-01T00:00:00",
                    "duration_hours": 1,
                    "accounts": [{"id": "123456789012", "name": "a", "regions": ["us-east-1"]}],
                },
                "baseline": {
                    "resources": [
                        {
                            "service": "rds",
                            "engine": "postgres",
                            "db_instance_class": "db.r5.xlarge",
                        }
                    ]
                },
            }
        )
    )
    monkeypatch.setattr(import_pricing, "scenario_paths", lambda: [scenario])
    data = _small_artifact()
    for region in data["services"]["rds"].values():
        del region["postgres"]["db.r5.xlarge"]
    glob = "rds.*.postgres.db.r5.xlarge.*"
    path = _write(tmp_path / "candidate" / "aws_pricing.json", data)
    report = import_pricing.validate(path, denylist=None, allow_removed=[glob])
    assert report.errors == [
        "exported service falls back: rds us-east-1 postgres.db.r5.xlarge.hourly_price "
        "(not in provenance.omitted)"
    ]

    data["provenance"]["omitted"].append(glob)
    _write(path, data)
    assert import_pricing.validate(path, denylist=None).errors == []
