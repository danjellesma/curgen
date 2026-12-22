"""``scripts/import_commitments_pricing.py`` is the gate for the commitment pricing handoff.

The Parquet table and its provenance are built outside this repository, so the only thing
standing between a bad or leaking artifact and ``pricing/`` is this script. These tests build
synthetic handoff directories — small EC2 Reserved Instance, EC2/ECS/Lambda Savings Plan tables
plus provenance and manifest — and exercise every acceptance rule: the manifest and provenance
digests, the JSON Schema, the exact Arrow schema, the natural primary key, the Reserved Instance
and Savings Plan arithmetic, the public-content scan, and the no-shrink guard.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import jsonschema
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "pricing" / "aws_commitments.schema.json"

_spec = importlib.util.spec_from_file_location(
    "curgen_import_commitments_pricing",
    REPO_ROOT / "scripts" / "import_commitments_pricing.py",
)
assert _spec is not None and _spec.loader is not None
import_commitments: ModuleType = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = import_commitments
_spec.loader.exec_module(import_commitments)

#: Column names in the order the contract fixes.
CONTRACT_COLUMNS = [
    "commitment_family",
    "service",
    "region",
    "offering_type",
    "lease_contract_length",
    "purchase_option",
    "instance_type",
    "instance_family",
    "operating_system",
    "tenancy",
    "engine",
    "deployment_option",
    "usage_component",
    "pricing_unit",
    "upfront_fee",
    "recurring_hourly_rate",
    "effective_rate",
    "normalization_factor",
]

TERM_HOURS = {"1yr": 8760, "3yr": 26280}

#: Assembled from pieces so this repository never carries a literal local path or data-file name;
#: the gate has to catch them coming from a handoff, not from source text.
LOCAL_PATH_SAMPLE = "/" + "home" + "/" + "analyst" + "/" + "rates" + "." + "csv"
CSV_NAME_SAMPLE = "export" + "." + "csv"


# --------------------------------------------------------------------------- fixture builders


def _ri_row(
    *,
    region: str = "us-east-1",
    service: str = "ec2",
    offering_type: str = "standard",
    lease: str = "1yr",
    option: str = "No Upfront",
    instance_type: str | None = "m5.large",
    instance_family: str | None = "m5",
    operating_system: str | None = "Linux",
    tenancy: str | None = "Shared",
    engine: str | None = None,
    deployment_option: str | None = None,
    usage_component: str = "instance",
    pricing_unit: str = "Hrs",
    upfront: float = 0.0,
    recurring: float = 0.096,
    normalization: float | None = 4.0,
    effective: float | None = None,
) -> dict[str, Any]:
    """One Reserved Instance row, with an amortized ``effective_rate`` unless overridden."""
    return {
        "commitment_family": "reserved_instance",
        "service": service,
        "region": region,
        "offering_type": offering_type,
        "lease_contract_length": lease,
        "purchase_option": option,
        "instance_type": instance_type,
        "instance_family": instance_family,
        "operating_system": operating_system,
        "tenancy": tenancy,
        "engine": engine,
        "deployment_option": deployment_option,
        "usage_component": usage_component,
        "pricing_unit": pricing_unit,
        "upfront_fee": upfront,
        "recurring_hourly_rate": recurring,
        "effective_rate": (
            round(recurring + upfront / TERM_HOURS[lease], 10) if effective is None else effective
        ),
        "normalization_factor": normalization,
    }


def _sp_row(
    *,
    service: str = "ec2",
    region: str = "us-east-1",
    offering_type: str = "ComputeSavingsPlans",
    lease: str = "1yr",
    option: str = "No Upfront",
    usage_component: str = "instance",
    pricing_unit: str = "Hrs",
    rate: float = 0.05,
    instance_type: str | None = None,
    instance_family: str | None = None,
    operating_system: str | None = None,
    tenancy: str | None = None,
    upfront: float | None = None,
    recurring: float | None = None,
    effective: float | None = None,
    normalization: float | None = None,
) -> dict[str, Any]:
    """One Savings Plan row, with NULL fees unless a test overrides them."""
    return {
        "commitment_family": "savings_plan",
        "service": service,
        "region": region,
        "offering_type": offering_type,
        "lease_contract_length": lease,
        "purchase_option": option,
        "instance_type": instance_type,
        "instance_family": instance_family,
        "operating_system": operating_system,
        "tenancy": tenancy,
        "engine": None,
        "deployment_option": None,
        "usage_component": usage_component,
        "pricing_unit": pricing_unit,
        "upfront_fee": upfront,
        "recurring_hourly_rate": recurring,
        "effective_rate": rate if effective is None else effective,
        "normalization_factor": normalization,
    }


def _base_rows() -> list[dict[str, Any]]:
    """A small Phase 1 table: EC2 RIs (all payment options, 1yr and 3yr, two regions),
    plus EC2, Fargate and Lambda Savings Plans."""
    return [
        _ri_row(region="us-east-1", option="All Upfront", upfront=120.0, recurring=0.0),
        _ri_row(region="us-east-1", option="Partial Upfront", upfront=60.0, recurring=0.03),
        _ri_row(region="us-east-1", option="No Upfront", upfront=0.0, recurring=0.096),
        _ri_row(
            region="us-east-1", lease="3yr", option="All Upfront", upfront=3000.0, recurring=0.0
        ),
        _ri_row(region="eu-west-1", option="No Upfront", recurring=0.10),
        _ri_row(
            region="eu-west-1", offering_type="convertible", option="No Upfront", recurring=0.11
        ),
        _sp_row(
            service="ec2",
            offering_type="EC2InstanceSavingsPlans",
            usage_component="instance",
            pricing_unit="Hrs",
            rate=0.05,
            instance_type="m5.large",
            instance_family="m5",
            tenancy="Shared",
        ),
        _sp_row(
            service="ec2",
            offering_type="ComputeSavingsPlans",
            usage_component="instance",
            pricing_unit="Hrs",
            rate=0.048,
            tenancy="Shared",
        ),
        _sp_row(
            service="ecs",
            usage_component="fargate_vcpu",
            pricing_unit="vCPU-Hours",
            rate=0.032,
        ),
        _sp_row(
            service="ecs",
            usage_component="fargate_memory",
            pricing_unit="GB-Hours",
            rate=0.0035,
        ),
        _sp_row(
            service="lambda",
            usage_component="lambda_duration",
            pricing_unit="GB-Seconds",
            rate=0.0000133,
        ),
        _sp_row(
            service="lambda",
            usage_component="lambda_request",
            pricing_unit="Requests",
            rate=0.0000002,
        ),
    ]


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per ``<service>.<family>.<offering_type>`` aggregates, sorted by key."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = f"{row['service']}.{row['commitment_family']}.{row['offering_type']}"
        groups.setdefault(key, []).append(row)
    result: dict[str, Any] = {}
    for key in sorted(groups):
        group = groups[key]
        rates = [row["effective_rate"] for row in group]
        result[key] = {
            "rows": len(group),
            "regions": len({row["region"] for row in group}),
            "distinct_instance_types": len(
                {row["instance_type"] for row in group if row["instance_type"]}
            ),
            "min_effective_rate": min(rates),
            "max_effective_rate": max(rates),
        }
    return result


def _provenance(rows: list[dict[str, Any]], digest: str) -> dict[str, Any]:
    """A conforming provenance document for ``rows``."""
    return {
        "version": "1.0.0",
        "last_updated": "2026-12-06",
        "parquet_file": import_commitments.PARQUET_NAME,
        "parquet_sha256": digest,
        "row_count": len(rows),
        "provenance": {
            "source": "AWS Price List API (public Reserved Instance and Savings Plans offer files)",
            "currency": "USD",
            "price_type": "Public Reserved Instance and Savings Plans list rates. No negotiated "
            "discounts, Capacity Reservations, or Spot.",
            "offers": {
                "AmazonEC2": "2026-11-01",
                "AWSComputeSavingsPlan": "2026-11-01",
            },
            "price_effective_date": "2026-11-01",
            "region_policy": "36 standard AWS regions including GovCloud; Local Zones, "
            "Wavelength Zones and Outposts excluded",
            "exported_slices": sorted(
                {f"{row['service']}.{row['commitment_family']}" for row in rows}
            ),
            "omitted": ["ec2.ap-east-2.reserved_instance.*"],
            "curation_notes": "Effective RI rates are recurring_hourly_rate + upfront_fee / "
            "(8760 or 26280). Savings Plan rates are the published discounted rate verbatim.",
            "generator_version": "0.1.0",
        },
        "summary": _summary(rows),
    }


TableBuilder = Callable[[list[dict[str, Any]], pa.Schema], pa.Table]
Mutator = Callable[[dict[str, Any]], None]


def _write_handoff(
    root: Path,
    rows: list[dict[str, Any]] | None = None,
    *,
    sort: bool = True,
    manifest: bool = True,
    table_builder: TableBuilder | None = None,
    mutate_provenance: Mutator | None = None,
    mutate_manifest: Mutator | None = None,
) -> Path:
    """Write a synthetic handoff directory and return it."""
    rows = _base_rows() if rows is None else rows
    root.mkdir(parents=True, exist_ok=True)
    schema = import_commitments.load_schema()
    keys = import_commitments.key_columns(schema)
    if sort:
        rows = sorted(
            rows,
            key=lambda row: tuple(
                row[name] if row[name] is not None else fill for name, fill in keys
            ),
        )
    arrow = import_commitments.arrow_schema(schema)
    parquet_path = root / import_commitments.PARQUET_NAME
    table = (
        table_builder(rows, arrow) if table_builder else pa.Table.from_pylist(rows, schema=arrow)
    )
    pq.write_table(table, parquet_path, compression="zstd")

    provenance = _provenance(rows, hashlib.sha256(parquet_path.read_bytes()).hexdigest())
    if mutate_provenance is not None:
        mutate_provenance(provenance)
    provenance_path = root / import_commitments.PROVENANCE_NAME
    provenance_path.write_text(json.dumps(provenance, indent=2) + "\n")

    if manifest:
        manifest_data = {
            "schema_version": "1.0.0",
            "exported_at": "2026-12-06T22:00:00Z",
            "exporter_commit": "0123456789abcdef0123456789abcdef01234567",
            "data_snapshot": "2026-12-06T2200Z",
            "files": {
                import_commitments.PARQUET_NAME: {
                    "sha256": hashlib.sha256(parquet_path.read_bytes()).hexdigest(),
                    "bytes": parquet_path.stat().st_size,
                    "row_count": len(rows),
                },
                import_commitments.PROVENANCE_NAME: {
                    "sha256": hashlib.sha256(provenance_path.read_bytes()).hexdigest(),
                    "bytes": provenance_path.stat().st_size,
                },
            },
        }
        if mutate_manifest is not None:
            mutate_manifest(manifest_data)
        (root / import_commitments.MANIFEST_NAME).write_text(
            json.dumps(manifest_data, indent=2) + "\n"
        )
    return root


# --------------------------------------------------------------------------- table builders


def _stringify_upfront(rows: list[dict[str, Any]], arrow: pa.Schema) -> pa.Table:
    """``upfront_fee`` as text, to prove the Arrow type check bites."""
    table = pa.Table.from_pylist(rows, schema=arrow)
    index = arrow.get_field_index("upfront_fee")
    text = pa.array([str(value) for value in table.column("upfront_fee").to_pylist()])
    return table.set_column(index, pa.field("upfront_fee", pa.string(), nullable=True), text)


def _reversed_columns(rows: list[dict[str, Any]], arrow: pa.Schema) -> pa.Table:
    """The same rows with the columns in the wrong order."""
    return pa.Table.from_pylist(rows, schema=pa.schema(list(reversed(arrow))))


def _renamed_column(rows: list[dict[str, Any]], arrow: pa.Schema) -> pa.Table:
    """A column the contract does not declare."""
    table = pa.Table.from_pylist(rows, schema=arrow)
    names = ["normalization" if name == "normalization_factor" else name for name in arrow.names]
    return table.rename_columns(names)


def _optional_region(rows: list[dict[str, Any]], arrow: pa.Schema) -> pa.Table:
    """A column the contract marks non-nullable shipped as optional."""
    table = pa.Table.from_pylist(rows, schema=arrow)
    index = arrow.get_field_index("region")
    return table.set_column(
        index, pa.field("region", pa.string(), nullable=True), table.column("region")
    )


# --------------------------------------------------------------------------- assertions


@pytest.fixture(autouse=True)
def isolate_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the script's import destination at the test's tmp directory.

    Without this, a handoff that imports cleanly would race the repository's real
    ``pricing/`` directory, and later no-shrink checks would compare against it.
    """
    target = tmp_path / "repo" / "pricing"
    monkeypatch.setattr(import_commitments, "RATES_DIR", target / "commitments")
    monkeypatch.setattr(
        import_commitments, "PROVENANCE_PATH", target / import_commitments.PROVENANCE_NAME
    )
    return target


def _errors(
    root: Path,
    *,
    denylist: Path | None = None,
    current_rates: Path | None = None,
    current_provenance: Path | None = None,
) -> list[str]:
    """Validate a handoff and return its errors."""
    report = import_commitments.validate(
        root / import_commitments.PARQUET_NAME,
        denylist=denylist,
        current_rates=current_rates,
        current_provenance=current_provenance,
    )
    return report.errors


def _rejected(errors: list[str], fragment: str) -> None:
    """Assert the gate rejected the handoff for ``fragment``."""
    assert errors, "expected the gate to reject the handoff"
    joined = " ".join(errors)
    assert fragment in joined, f"expected {fragment!r} in the rejection, got: {joined}"


@pytest.fixture
def handoff(tmp_path: Path) -> Path:
    """A valid synthetic handoff directory."""
    return _write_handoff(tmp_path / "handoff")


# --------------------------------------------------------------------------- schema contract


class TestSchemaContract:
    """The schema file is the contract every other check derives from."""

    def test_schema_is_a_valid_draft_2020_12_schema(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text())
        jsonschema.Draft202012Validator.check_schema(schema)

    def test_parquet_columns_are_the_18_contract_columns_in_order(self) -> None:
        schema = import_commitments.load_schema()
        assert [spec["name"] for spec in schema["parquet_columns"]] == CONTRACT_COLUMNS

    def test_every_column_declares_a_known_arrow_type(self) -> None:
        schema = import_commitments.load_schema()
        for spec in schema["parquet_columns"]:
            assert spec["type"] in import_commitments.ARROW_TYPES
            assert isinstance(spec["nullable"], bool)
            assert spec["description"]

    def test_natural_primary_key_has_the_12_contract_expressions(self) -> None:
        schema = import_commitments.load_schema()
        assert len(schema["natural_primary_key"]) == 12
        columns = [name for name, _fill in import_commitments.key_columns(schema)]
        assert columns == [
            "commitment_family",
            "service",
            "region",
            "offering_type",
            "lease_contract_length",
            "purchase_option",
            "instance_type",
            "operating_system",
            "tenancy",
            "engine",
            "deployment_option",
            "usage_component",
        ]
        assert set(columns) <= set(CONTRACT_COLUMNS)

    def test_schema_text_carries_no_private_content(self) -> None:
        raw = SCHEMA_PATH.read_text()
        for pattern in import_commitments.BUILTIN_FORBIDDEN:
            assert not re.search(pattern, raw, flags=re.IGNORECASE)


# --------------------------------------------------------------------------- happy path


class TestValidHandoff:
    """A conforming handoff passes and imports exactly the two public files."""

    def test_valid_handoff_passes_every_check(self, handoff: Path) -> None:
        assert _errors(handoff) == []

    def test_check_only_exit_zero_and_copies_nothing(
        self, handoff: Path, isolate_target: Path
    ) -> None:
        argv = [str(handoff), "--check-only", "--denylist", "/nonexistent"]
        assert import_commitments.main(argv) == 0
        assert not isolate_target.exists()

    def test_import_writes_rates_and_provenance_but_not_manifest(
        self, handoff: Path, isolate_target: Path
    ) -> None:
        assert import_commitments.main([str(handoff), "--denylist", "/nonexistent"]) == 0
        imported_provenance = isolate_target / import_commitments.PROVENANCE_NAME
        imported = import_commitments.read_current(
            isolate_target / "commitments", import_commitments.load_schema()
        )
        assert imported.equals(pq.read_table(handoff / import_commitments.PARQUET_NAME))
        assert (
            imported_provenance.read_bytes()
            == (handoff / import_commitments.PROVENANCE_NAME).read_bytes()
        )
        assert {path.name for path in isolate_target.iterdir()} == {
            "commitments",
            import_commitments.PROVENANCE_NAME,
            "pricing.lock.json",
        }

    def test_import_removes_files_the_delivery_no_longer_has(
        self, handoff: Path, tmp_path: Path
    ) -> None:
        target = tmp_path / "rates"
        target.mkdir()
        (target / "gone.savings_plan.csv").write_text("region\n")
        written = import_commitments.import_rates(handoff / import_commitments.PARQUET_NAME, target)
        assert sorted(target.iterdir()) == written

    def test_import_refuses_a_rate_the_files_cannot_reproduce(
        self, tmp_path: Path, isolate_target: Path
    ) -> None:
        """Inside the gate's tolerance, but not what the two fees add up to."""
        rows = _base_rows()
        victim = next(row for row in rows if row["commitment_family"] == "reserved_instance")
        victim["effective_rate"] += 5e-7
        handoff = _write_handoff(tmp_path / "drift", rows)
        assert _errors(handoff) == []
        assert import_commitments.main([str(handoff), "--denylist", "/nonexistent"]) == 1
        assert list(isolate_target.iterdir()) == []

    def test_import_records_the_delivery_in_the_lock_file(
        self, handoff: Path, isolate_target: Path
    ) -> None:
        assert import_commitments.main([str(handoff), "--denylist", "/nonexistent"]) == 0
        lock = json.loads((isolate_target / "pricing.lock.json").read_text())
        entry = lock["aws_commitments"]
        assert entry["exporter_commit"] == "0123456789abcdef0123456789abcdef01234567"
        assert entry["data_snapshot"] == "2026-12-06T2200Z"
        for name, digest in entry["files"].items():
            assert digest == hashlib.sha256((isolate_target / name).read_bytes()).hexdigest()

    def test_import_without_a_manifest_is_refused(
        self, tmp_path: Path, isolate_target: Path
    ) -> None:
        handoff = _write_handoff(tmp_path / "bare", manifest=False)
        argv = [str(handoff), "--denylist", "/nonexistent"]
        assert import_commitments.main([*argv, "--check-only"]) == 0
        assert import_commitments.main(argv) == 1
        assert not isolate_target.exists()

    def test_missing_handoff_file_is_a_usage_error(self, tmp_path: Path) -> None:
        assert import_commitments.main([str(tmp_path / "absent")]) == 2
        handoff = _write_handoff(tmp_path / "noprov")
        (handoff / import_commitments.PROVENANCE_NAME).unlink()
        assert import_commitments.main([str(handoff)]) == 2


# --------------------------------------------------------------------------- digests


class TestDigestsAndManifest:
    """The manifest and the provenance must describe the Parquet file the handoff carries."""

    def test_manifest_sha256_mismatch_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(manifest: dict[str, Any]) -> None:
            manifest["files"][import_commitments.PARQUET_NAME]["sha256"] = "0" * 64

        handoff = _write_handoff(tmp_path / "handoff", mutate_manifest=corrupt)
        _rejected(_errors(handoff), "sha256 mismatch")

    def test_manifest_bytes_mismatch_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(manifest: dict[str, Any]) -> None:
            manifest["files"][import_commitments.PARQUET_NAME]["bytes"] = 1

        handoff = _write_handoff(tmp_path / "handoff", mutate_manifest=corrupt)
        _rejected(_errors(handoff), "bytes mismatch")

    def test_manifest_row_count_mismatch_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(manifest: dict[str, Any]) -> None:
            manifest["files"][import_commitments.PARQUET_NAME]["row_count"] = 1

        handoff = _write_handoff(tmp_path / "handoff", mutate_manifest=corrupt)
        _rejected(_errors(handoff), "row_count mismatch")

    def test_provenance_sha256_is_always_checked_without_a_manifest(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["parquet_sha256"] = "0" * 64

        handoff = _write_handoff(tmp_path / "handoff", manifest=False, mutate_provenance=corrupt)
        _rejected(_errors(handoff), "parquet_sha256")

    def test_provenance_row_count_is_always_checked(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["row_count"] = 999

        handoff = _write_handoff(tmp_path / "handoff", manifest=False, mutate_provenance=corrupt)
        _rejected(_errors(handoff), "row_count")


# --------------------------------------------------------------------------- provenance shape


class TestProvenanceSchema:
    """The provenance document must match ``pricing/aws_commitments.schema.json``."""

    def test_missing_required_field_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            del provenance["row_count"]

        handoff = _write_handoff(tmp_path / "handoff", mutate_provenance=corrupt)
        _rejected(_errors(handoff), "'row_count' is a required property")

    def test_bad_digest_format_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["parquet_sha256"] = "not-a-digest"

        handoff = _write_handoff(tmp_path / "handoff", mutate_provenance=corrupt)
        _rejected(_errors(handoff), "provenance schema")

    def test_unknown_summary_key_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["summary"] = {"ec2.reserved_instance.mystery": {"rows": 1}}

        handoff = _write_handoff(tmp_path / "handoff", mutate_provenance=corrupt)
        _rejected(_errors(handoff), "provenance schema")

    def test_provenance_must_be_a_json_object(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff")
        (handoff / import_commitments.PROVENANCE_NAME).write_text("[]\n")
        _rejected(_errors(handoff), "must be a JSON object")

    def test_provenance_must_be_valid_json(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff")
        (handoff / import_commitments.PROVENANCE_NAME).write_text("{not json")
        _rejected(_errors(handoff), "not valid JSON")


# --------------------------------------------------------------------------- Arrow schema


class TestParquetSchema:
    """The Parquet file's columns, types and nullability must match the contract exactly."""

    def test_wrong_column_name_is_rejected(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff", table_builder=_renamed_column)
        _rejected(_errors(handoff), "column names or order differ")

    def test_wrong_column_order_is_rejected(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff", table_builder=_reversed_columns)
        _rejected(_errors(handoff), "column names or order differ")

    def test_wrong_arrow_type_is_rejected(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff", table_builder=_stringify_upfront)
        _rejected(_errors(handoff), "upfront_fee has type string")

    def test_nullable_column_marked_optional_is_rejected(self, tmp_path: Path) -> None:
        handoff = _write_handoff(tmp_path / "handoff", table_builder=_optional_region)
        _rejected(_errors(handoff), "region is nullable=True")

    def test_null_in_non_nullable_column_is_rejected(self) -> None:
        schema = import_commitments.load_schema()
        arrow = import_commitments.arrow_schema(schema)
        table = pa.Table.from_arrays(
            [pa.array([None], type=field.type) for field in arrow],
            schema=arrow,
        )
        report = import_commitments.Report()
        import_commitments.check_parquet_schema(table, schema, report)
        _rejected(report.errors, "NULL value(s)")


# --------------------------------------------------------------------------- value bounds


class TestColumnValues:
    """Enums, the region pattern and the positive effective rate are enforced."""

    def test_unknown_purchase_option_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(option="Heavy Utilization")]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "outside the contract enum")

    def test_non_standard_region_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(region="us-east-1a")]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "not matching")

    def test_non_positive_effective_rate_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _sp_row(region="eu-west-1", rate=0.0)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "not strictly above")


# --------------------------------------------------------------------------- primary key


class TestNaturalPrimaryKey:
    """Duplicate keys and unsorted rows are both rejected."""

    def test_duplicate_key_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(option="No Upfront", recurring=0.099)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "duplicate natural primary keys")

    def test_unsorted_rows_are_rejected(self, tmp_path: Path) -> None:
        rows = list(reversed(_base_rows()))
        handoff = _write_handoff(tmp_path / "handoff", rows, sort=False)
        _rejected(_errors(handoff), "not sorted by the natural primary key")


# --------------------------------------------------------------------------- RI invariants


class TestReservedInstanceInvariants:
    """Payment option and amortization rules for Reserved Instance rows."""

    def test_all_upfront_with_recurring_rate_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(option="All Upfront", upfront=120.0, recurring=0.05)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "'All Upfront' rows must have")

    def test_no_upfront_with_upfront_fee_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(option="No Upfront", upfront=5.0, recurring=0.1)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "'No Upfront' rows must have")

    def test_partial_upfront_without_recurring_rate_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _ri_row(option="Partial Upfront", upfront=60.0, recurring=0.0)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "'Partial Upfront' rows must have")

    def test_wrong_effective_rate_is_rejected(self, tmp_path: Path) -> None:
        rows = [
            *_base_rows(),
            _ri_row(option="All Upfront", upfront=120.0, recurring=0.0, effective=0.05),
        ]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "effective_rate must equal")

    def test_three_year_amortizes_over_26280_hours(self, tmp_path: Path) -> None:
        rows = [_ri_row(lease="3yr", option="All Upfront", upfront=3000.0, recurring=0.0)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        assert _errors(handoff) == []

        rows[0]["effective_rate"] = round(3000.0 / 8760, 10)
        one_year = _write_handoff(tmp_path / "one-year", rows)
        _rejected(_errors(one_year), "effective_rate must equal")


# --------------------------------------------------------------------------- SP invariants


class TestSavingsPlanInvariants:
    """Savings Plan rows carry NULL fees and a positive effective rate."""

    def test_non_null_upfront_fee_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _sp_row(region="eu-west-1", upfront=10.0)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "savings_plan rows must have NULL")

    def test_non_null_recurring_rate_is_rejected(self, tmp_path: Path) -> None:
        rows = [*_base_rows(), _sp_row(region="eu-west-1", recurring=0.01)]
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "savings_plan rows must have NULL")


# --------------------------------------------------------------------------- hygiene


class TestPublicContentScan:
    """No local path, internal file name or denylisted name may reach pricing/."""

    def test_forbidden_text_in_provenance_is_rejected(self, tmp_path: Path) -> None:
        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["provenance"]["curation_notes"] = f"rates from {LOCAL_PATH_SAMPLE}"

        handoff = _write_handoff(tmp_path / "handoff", mutate_provenance=corrupt)
        _rejected(_errors(handoff), "forbidden content in aws_commitments_provenance.json")

    def test_forbidden_string_in_parquet_is_rejected(self, tmp_path: Path) -> None:
        rows = _base_rows()
        rows[0]["instance_type"] = CSV_NAME_SAMPLE
        handoff = _write_handoff(tmp_path / "handoff", rows)
        _rejected(_errors(handoff), "forbidden content in aws_commitments.parquet column")

    def test_denylist_patterns_are_applied(self, tmp_path: Path) -> None:
        denylist = tmp_path / "denylist.txt"
        denylist.write_text("internal-only\n")

        def corrupt(provenance: dict[str, Any]) -> None:
            provenance["provenance"]["curation_notes"] = "computed by internal-only tooling"

        handoff = _write_handoff(tmp_path / "handoff", mutate_provenance=corrupt)
        _rejected(_errors(handoff, denylist=denylist), "forbidden content")


# --------------------------------------------------------------------------- no shrink


class TestNoShrink:
    """A refreshed handoff may grow, but never drop a slice or a region within one."""

    def _current(self, tmp_path: Path) -> Path:
        current = _write_handoff(tmp_path / "current")
        import_commitments.import_rates(
            current / import_commitments.PARQUET_NAME, current / "commitments"
        )
        return current

    def test_dropped_slice_is_rejected(self, tmp_path: Path) -> None:
        current = self._current(tmp_path)
        rows = [row for row in _base_rows() if row["service"] != "ecs"]
        candidate = _write_handoff(tmp_path / "candidate", rows)
        errors = _errors(
            candidate,
            current_rates=current / "commitments",
            current_provenance=current / import_commitments.PROVENANCE_NAME,
        )
        _rejected(errors, "exported_slices dropped")

    def test_dropped_region_is_rejected(self, tmp_path: Path) -> None:
        current = self._current(tmp_path)
        rows = [row for row in _base_rows() if row["region"] != "eu-west-1"]
        candidate = _write_handoff(tmp_path / "candidate", rows)
        errors = _errors(
            candidate,
            current_rates=current / "commitments",
            current_provenance=current / import_commitments.PROVENANCE_NAME,
        )
        _rejected(errors, "regions dropped: ['eu-west-1']")

    def _compare(self, tmp_path: Path, rows: list[dict[str, Any]], **allow: list[str]) -> Any:
        current = self._current(tmp_path)
        candidate = _write_handoff(tmp_path / "candidate", rows)
        return import_commitments.validate(
            candidate / import_commitments.PARQUET_NAME,
            denylist=None,
            current_rates=current / "commitments",
            current_provenance=current / import_commitments.PROVENANCE_NAME,
            **allow,
        )

    def test_removed_rate_needs_sign_off(self, tmp_path: Path) -> None:
        # A row with NULL key columns, in a region and slice that keep other rows.
        rows = _base_rows()
        slices = Counter((row["service"], row["commitment_family"], row["region"]) for row in rows)
        victim = next(
            row
            for row in rows
            if slices[(row["service"], row["commitment_family"], row["region"])] > 1
        )
        rows.remove(victim)
        _rejected(self._compare(tmp_path, rows).errors, "1 price(s) removed")
        accepted = self._compare(tmp_path, rows, allow_removed=[f"*.{victim['service']}.*"])
        assert accepted.errors == []
        assert accepted.accepted == {"removed": [f"*.{victim['service']}.*"]}

    def test_large_savings_plan_move_needs_sign_off(self, tmp_path: Path) -> None:
        rows = _base_rows()
        victim = next(row for row in rows if row["commitment_family"] == "savings_plan")
        victim["effective_rate"] *= 2
        _rejected(self._compare(tmp_path, rows).errors, "1 price(s) moved by more than 10%")
        assert self._compare(tmp_path, rows, allow_price_change=["savings_plan.*"]).errors == []

    def test_growing_handoff_passes(self, tmp_path: Path) -> None:
        current = self._current(tmp_path)
        rows = [*_base_rows(), _ri_row(region="us-west-2", option="No Upfront", recurring=0.12)]
        candidate = _write_handoff(tmp_path / "candidate", rows)
        errors = _errors(
            candidate,
            current_rates=current / "commitments",
            current_provenance=current / import_commitments.PROVENANCE_NAME,
        )
        assert errors == []
