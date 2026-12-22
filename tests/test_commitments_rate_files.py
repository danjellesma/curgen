"""The CSV rate files hold exactly the rates they were given."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from curgen.commitments import rate_files

COMPUTE = {
    "commitment_family": "savings_plan",
    "service": "lambda",
    "region": "us-east-1",
    "offering_type": "ComputeSavingsPlans",
    "lease_contract_length": "1yr",
    "purchase_option": "No Upfront",
    "instance_type": None,
    "instance_family": None,
    "operating_system": None,
    "tenancy": None,
    "engine": None,
    "deployment_option": None,
    "usage_component": "lambda_duration",
    "pricing_unit": "GB-Seconds",
    "upfront_fee": None,
    "recurring_hourly_rate": None,
    "effective_rate": 1.383336e-05,
    "normalization_factor": None,
}
RESERVED = {
    **COMPUTE,
    "commitment_family": "reserved_instance",
    "service": "ec2",
    "offering_type": "standard",
    "purchase_option": "Partial Upfront",
    "instance_type": "m5.large",
    "instance_family": "m5",
    "operating_system": "Linux",
    "tenancy": "Shared",
    "usage_component": "instance",
    "pricing_unit": "Hrs",
    "upfront_fee": 438.0,
    "recurring_hourly_rate": 0.05,
    "effective_rate": 0.1,
    "normalization_factor": 4.0,
}


def _by_identity(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: str(sorted(row.items(), key=lambda item: item[0])))


def test_rows_survive_the_round_trip(tmp_path: Path) -> None:
    rows = [
        RESERVED,
        {**RESERVED, "region": "eu-west-1", "upfront_fee": 500.5, "effective_rate": 0.1071347032},
        {**RESERVED, "instance_type": "m5.metal", "normalization_factor": None},
        COMPUTE,
        {**COMPUTE, "region": "eu-west-1", "effective_rate": 2e-07},
    ]
    paths = rate_files.write_rates(rows, tmp_path)
    assert [path.name for path in paths] == ["ec2.reserved_instance.csv", "lambda.savings_plan.csv"]
    read = [row for path in paths for row in rate_files.read_rates(path)]
    assert _by_identity(read) == _by_identity(rows)


def test_a_line_is_one_offering_with_a_column_per_region(tmp_path: Path) -> None:
    rows = [{**RESERVED, "region": "us-west-2"}, RESERVED]
    (path,) = rate_files.write_rates(rows, tmp_path)
    header, *lines = path.read_text().splitlines()
    assert header.endswith(",normalization_factor,us-east-1,us-west-2")
    assert "engine" not in header
    assert len(lines) == 1
    assert lines[0].endswith(",4,438+0.05,438+0.05")


def test_row_order_does_not_change_the_files(tmp_path: Path) -> None:
    rows = [{**RESERVED, "instance_type": f"m5.{n}xlarge"} for n in (4, 2, 8)]
    (path,) = rate_files.write_rates(rows, tmp_path)
    first = path.read_bytes()
    rate_files.write_rates(reversed(rows), tmp_path)
    assert path.read_bytes() == first


@pytest.mark.parametrize(("region", "count"), [("us-east-1", 1), ("eu-west-1", 0), ("tenancy", 0)])
def test_reading_one_region(tmp_path: Path, region: str, count: int) -> None:
    (path,) = rate_files.write_rates([RESERVED], tmp_path)
    assert len(list(rate_files.read_rates(path, region))) == count
