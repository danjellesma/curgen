"""``pricing/aws_pricing.schema.json`` is the contract for externally produced pricing data.

The schema is what an exporter builds against, so it has to say exactly what
``PricingLoader`` reads -- no more (an exporter would source prices nobody uses) and no
less (a key CURGen reads but the schema omits would silently fall back). These tests pin
both directions statically, by parsing every ``_lookup``/``_traverse`` call in
``src/curgen/pricing.py``, and cover the import gate in ``scripts/import_pricing.py``.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import hashlib
import importlib.util
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PRICING_SOURCE = REPO_ROOT / "src" / "curgen" / "pricing.py"
ARTIFACT = REPO_ROOT / "pricing" / "aws_pricing.json"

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
            and node.func.attr in ("_lookup", "_traverse")
        ):
            continue
        service, _region, *path = node.args
        if any(isinstance(arg, ast.Starred) for arg in node.args):
            continue  # the generic helpers themselves
        segments = tuple(
            arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else VAR
            for arg in path
        )
        if isinstance(service, ast.Constant):
            found.append((node.lineno, node.func.attr, service.value, segments))
        else:
            # get_hourly_price(service, region, instance_type[, operating_system,
            # tenancy]): only ever called for ec2 (expansion.py, and the EKS
            # node-group fallback). The platform lookup is EC2-only too.
            assert node.func.attr == "_traverse" and segments in (
                (VAR, "hourly_price"),
                (VAR, "platforms", VAR, VAR),
            ), (
                f"pricing.py:{node.lineno}: new lookup with a non-literal service; "
                "teach this test which services it serves"
            )
            found.append((node.lineno, node.func.attr, "ec2", segments))
    return found


LOOKUPS = _code_lookups()


def _resolves(node: dict[str, Any], segments: tuple[str | None, ...], *, leaf: bool) -> bool:
    """Whether ``segments`` is a path the schema declares under ``node``."""
    if not segments:
        return not leaf or node.get("type") in ("number", "integer")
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


def test_bundled_artifact_validates() -> None:
    data = json.loads(ARTIFACT.read_text())
    errors = list(jsonschema.Draft202012Validator(SCHEMA).iter_errors(data))
    assert errors == [], [e.message for e in errors[:5]]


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
    omitted = set(json.loads(ARTIFACT.read_text())["provenance"]["omitted"])
    assert {
        "s3.*.storage.DEEP_ARCHIVE.per_gb_month",
        "ecs.*.fargate_spot.*",
        "sns.us-gov-east-1.publish.fifo_per_million",
        "sns.us-gov-west-1.publish.fifo_per_million",
        "rds.*.sqlserver-ee.db.m7i.2xlarge.*",
    } <= omitted


def _strict_artifact() -> dict[str, Any]:
    """A schema-2.1.0 artifact: the bundled one, already complete via ``omitted``.

    The bundled artifact is now itself a strict delivery, so the tests below
    mutate a copy of its real provenance instead of synthesising one. That keeps
    the deliberately omitted keys (S3 Deep Archive, ECS Fargate Spot, the SQL
    Server EE classes and the rest) in scope for the completeness check.
    """
    data = copy.deepcopy(json.loads(ARTIFACT.read_text()))
    data["version"] = "2.2.0"
    provenance = data.setdefault("provenance", {})
    provenance.setdefault("exported_services", SERVICES)
    provenance.setdefault("preserved_services", [])
    return data


def _validate(
    tmp_path: Path,
    data: dict[str, Any],
    *,
    denylist: Path | None = None,
    json_schema: bool = True,
) -> list[str]:
    """Run the import gate (without scenarios) and return its errors.

    ``json_schema=False`` skips only :func:`check_schema`, which spends ~5s
    validating the whole 5.7 MB artifact. Use it for rejection tests whose
    expected error comes from a different check: they assert that error is
    *present*, so a schema error alongside it could never fail them anyway.
    Tests asserting an exact error list, or an error the schema raises, keep it.
    """
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    with contextlib.ExitStack() as stack:
        if not json_schema:
            stack.enter_context(mock.patch.object(import_pricing, "check_schema", lambda *_: None))
        report = import_pricing.validate(path, denylist=denylist, run_scenarios=False)
    errors: list[str] = report.errors
    return errors


def test_import_accepts_complete_strict_artifact(tmp_path: Path) -> None:
    assert _validate(tmp_path, _strict_artifact()) == []


def test_import_rejects_missing_key_not_listed_as_omitted(tmp_path: Path) -> None:
    data = _strict_artifact()
    del data["services"]["natgateway"]["us-east-1"]["data_processing_per_gb"]
    errors = _validate(tmp_path, data, json_schema=False)
    assert any("natgateway.us-east-1.data_processing_per_gb" in e for e in errors), errors


def test_import_accepts_missing_subtree_when_every_leaf_is_omitted(tmp_path: Path) -> None:
    data = _strict_artifact()
    for region in data["services"]["dynamodb"].values():
        del region["on_demand"]
    data["provenance"]["omitted"].append("dynamodb.*.on_demand.*")
    assert _validate(tmp_path, data) == []


def test_import_requires_provenance_from_2_1(tmp_path: Path) -> None:
    data = _strict_artifact()
    del data["provenance"]
    assert any("provenance" in e for e in _validate(tmp_path, data))


def test_import_rejects_unaccounted_service(tmp_path: Path) -> None:
    data = _strict_artifact()
    data["provenance"]["exported_services"] = [s for s in SERVICES if s != "kms"]
    assert any("unaccounted ['kms']" in e for e in _validate(tmp_path, data, json_schema=False))


@pytest.mark.parametrize(
    "notes",
    [
        "built from instance_pricing.csv",
        "cached at /home/someone/cache",
        r"saved to C:\\Users\\someone",
    ],
)
def test_import_rejects_builtin_forbidden_content(tmp_path: Path, notes: str) -> None:
    data = _strict_artifact()
    data["provenance"]["curation_notes"] = notes
    assert any("forbidden content" in e for e in _validate(tmp_path, data, json_schema=False))


def test_import_rejects_denylisted_names(tmp_path: Path) -> None:
    denylist = tmp_path / "denylist"
    denylist.write_text("secretproject\n")
    data = _strict_artifact()
    data["provenance"]["curation_notes"] = "exported by SecretProject"
    assert any(
        "forbidden content" in e
        for e in _validate(tmp_path, data, denylist=denylist, json_schema=False)
    )


def test_import_requires_a_date_for_every_exported_services_offer(tmp_path: Path) -> None:
    data = _strict_artifact()
    del data["provenance"]["offers"]["AWSDataTransfer"]
    errors = _validate(tmp_path, data, json_schema=False)
    assert any("s3's offer(s) ['AWSDataTransfer']" in e for e in errors), errors


@pytest.mark.parametrize("glob", ["ec2.*", "ec2.*.*", "rds.us-east-1.*"])
def test_import_rejects_globs_that_cover_a_whole_region_block(tmp_path: Path, glob: str) -> None:
    data = _strict_artifact()
    data["provenance"]["omitted"].append(glob)
    assert any("provenance.omitted" in e for e in _validate(tmp_path, data))


def test_import_rejects_dropped_region(tmp_path: Path) -> None:
    data = _strict_artifact()
    del data["services"]["kms"]["eu-west-1"]
    assert any(
        "kms: regions dropped: ['eu-west-1']" in e
        for e in _validate(tmp_path, data, json_schema=False)
    )


def test_import_rejects_out_of_bounds_price(tmp_path: Path) -> None:
    data = _strict_artifact()
    data["services"]["natgateway"]["us-east-1"]["hourly_price"] = 0
    assert any("natgateway.us-east-1.hourly_price" in e for e in _validate(tmp_path, data))


def test_import_checks_manifest_sha256(tmp_path: Path) -> None:
    data = _strict_artifact()
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data))
    manifest = {"schema_version": data["version"], "sha256": hashlib.sha256(b"other").hexdigest()}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with mock.patch.object(import_pricing, "check_schema", lambda *_: None):
        report = import_pricing.validate(path, denylist=None, run_scenarios=False)
    assert any("sha256 mismatch" in e for e in report.errors)


def test_fallback_comparison_covers_every_scenario_but_the_10k_scale_runs() -> None:
    paths = {
        p.relative_to(REPO_ROOT / "scenarios").as_posix() for p in import_pricing.scenario_paths()
    }
    assert {"teaching/baseline_example.yaml", "scale/large_multi_service.yaml"} <= paths
    assert {"archetypes/mid_size_saas.yaml", "scale/1k_resources.yaml"} <= paths
    assert not any(p.startswith("presets/") or "10k" in p or "50k" in p for p in paths)


@pytest.mark.slow
def test_import_rejects_exported_service_that_still_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through the scenario runs. Remove a class a bundled scenario
    uses; the gate must reject the resulting fallback unless it is omitted.

    The gate runs each scenario through the CLI twice per validation (current and
    candidate artifact). Only ``baseline_example`` is needed to exercise it: it is
    the smallest scenario that launches a ``db.r5.xlarge`` postgres instance.
    Running the full comparison set here took ~4 minutes for no extra coverage;
    which scenarios the gate selects is checked by the test above.
    """
    monkeypatch.setattr(
        import_pricing,
        "scenario_paths",
        lambda: [REPO_ROOT / "scenarios" / "teaching" / "baseline_example.yaml"],
    )
    data = _strict_artifact()
    for region in data["services"]["rds"].values():
        region["postgres"].pop("db.r5.xlarge", None)
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    report = import_pricing.validate(path, denylist=None, run_scenarios=True)
    assert report.errors == [
        "exported service falls back: rds us-east-1 postgres.db.r5.xlarge.hourly_price "
        "(not in provenance.omitted)"
    ]

    data["provenance"]["omitted"].append("rds.*.postgres.db.r5.xlarge.*")
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    assert import_pricing.validate(path, denylist=None, run_scenarios=True).errors == []
