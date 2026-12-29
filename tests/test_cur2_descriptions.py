"""CUR 2.0 ``line_item_line_item_description`` rendering.

``src/curgen/observers/cur2.py`` computes the description column for every
usage chunk with ``_line_item_description_column``: it calls
``describe_usage`` once per distinct attribute combination and lets any text a
commitment row already carries win. That contract has three consequences this
module verifies against real director runs:

* every row -- usage, fee or commitment -- must have a non-empty description,
  because a blank column makes downstream cost attribution lose its only
  human-readable label;
* Reserved Instance and Savings Plan rows must keep their commitment wording,
  not the On-Demand text generated underneath it;
* plain On-Demand rows must be exactly what ``describe_usage`` produces for
  their own attributes, so the Parquet text and the unit-tested wording
  cannot drift apart.

Three teaching scenarios are each run once per module (plain On-Demand, RIs and
Savings Plans) and queried with DuckDB, so the assertions are the ones a
consumer of the emitted Parquet would run. The final unit tests exercise
``_line_item_description_column`` directly on a hand-built frame to pin the
coalesce behaviour and the zero-commitment fast path independently of any
scenario.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pyarrow as pa
import pytest

from curgen.director import FluxDirector
from curgen.line_item_descriptions import describe_usage
from curgen.observers.cur2 import CUR2Observer, _line_item_description_column
from curgen.scenario import load_scenario

SCENARIO_DIR = Path(__file__).parent.parent / "scenarios" / "teaching"

#: One run per description path: generated On-Demand text, RI wording and
#: Savings Plan wording. Keys are also the parametrisation ids.
SCENARIOS: tuple[tuple[str, Path], ...] = (
    ("plain", SCENARIO_DIR / "cost_change_detection.yaml"),
    ("reserved_instances", SCENARIO_DIR / "reserved_instances.yaml"),
    ("savings_plans", SCENARIO_DIR / "savings_plans.yaml"),
    ("spot_instances", SCENARIO_DIR / "spot_instances.yaml"),
)

#: The generated wording for the unit-test row, pinned so a wording change is
#: a deliberate, visible test update rather than a silent drift.
M5_ON_DEMAND_DESCRIPTION = "$0.096 per On Demand Linux m5.large Instance Hour"


def _run(scenario_path: Path, out: Path) -> Path:
    """Run a teaching scenario with only a CUR 2.0 observer attached."""
    scenario = load_scenario(str(scenario_path))
    director = FluxDirector(
        scenario=scenario,
        output_dir=out,
        scenario_path=str(scenario_path),
    )
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return out


def _connect(out: Path) -> tuple[duckdb.DuckDBPyConnection, str]:
    """A UTC DuckDB connection over every partition of a run's CUR 2.0 output."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "curgen-cur2-00001.zstd.parquet")
    return con, glob


def _scalar(out: Path, sql: str, **params: str) -> Any:
    """Run one scalar query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        row = con.execute(sql.format(p=glob, **params)).fetchone()
    finally:
        con.close()
    assert row is not None
    return row[0]


def _rows(out: Path, sql: str, **params: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        return con.execute(sql.format(p=glob, **params)).fetchall()
    finally:
        con.close()


@pytest.fixture(scope="module")
def run_dirs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Run every teaching scenario once, keyed by its :data:`SCENARIOS` name."""
    return {name: _run(path, tmp_path_factory.mktemp(f"cur2_{name}")) for name, path in SCENARIOS}


@pytest.mark.parametrize("name", [name for name, _ in SCENARIOS])
def test_every_row_has_a_non_empty_description(run_dirs: dict[str, Path], name: str) -> None:
    """No CUR 2.0 row may carry a null or blank line item description."""
    out = run_dirs[name]
    rows = _scalar(out, "SELECT count(*) FROM read_parquet('{p}')")
    assert rows > 0, f"{name}: the run produced no CUR 2.0 rows"

    missing = _scalar(
        out,
        """
        SELECT count(*) FROM read_parquet('{p}')
        WHERE line_item_line_item_description IS NULL
           OR line_item_line_item_description = ''
        """,
    )
    assert missing == 0, f"{name}: {missing} of {rows} rows have no description"


def test_on_demand_instance_hours_match_describe_usage(run_dirs: dict[str, Path]) -> None:
    """Plain EC2 On-Demand hours are described exactly as ``describe_usage`` says."""
    rows = _rows(
        run_dirs["plain"],
        """
        SELECT
            line_item_product_code,
            line_item_usage_type,
            line_item_operation,
            pricing_unit,
            line_item_unblended_rate,
            product_region_code,
            product_instance_type,
            line_item_line_item_description
        FROM read_parquet('{p}')
        WHERE line_item_line_item_type = 'Usage'
          AND line_item_usage_type LIKE 'BoxUsage:%'
        """,
    )
    assert rows, "the plain scenario produced no On-Demand EC2 instance hours"
    for (
        product_code,
        usage_type,
        operation,
        pricing_unit,
        rate,
        region,
        instance_type,
        description,
    ) in rows:
        instance = instance_type or usage_type.partition(":")[2]
        expected = describe_usage(
            product_code=product_code,
            usage_type=usage_type,
            operation=operation,
            pricing_unit=pricing_unit,
            rate=float(rate),
            region=region,
            instance_type=instance_type or "",
        )
        assert description == expected
        assert description.startswith("$")
        assert description.endswith(f" per On Demand Linux {instance} Instance Hour")


@pytest.mark.parametrize(
    ("name", "line_item_type", "pattern"),
    [
        ("reserved_instances", "DiscountedUsage", r".+, \S+ reserved instance applied"),
        ("savings_plans", "SavingsPlanCoveredUsage", r"Savings Plan .+"),
    ],
)
def test_commitment_rows_keep_their_commitment_wording(
    run_dirs: dict[str, Path], name: str, line_item_type: str, pattern: str
) -> None:
    """RI and Savings Plan rows keep the wording the allocator wrote for them."""
    descriptions = [
        row[0]
        for row in _rows(
            run_dirs[name],
            """
            SELECT line_item_line_item_description FROM read_parquet('{p}')
            WHERE line_item_line_item_type = '{line_item_type}'
            """,
            line_item_type=line_item_type,
        )
    ]
    assert descriptions, f"{name}: the run produced no {line_item_type} rows"
    for description in descriptions:
        assert re.fullmatch(pattern, description), description


def _description_frame() -> pl.DataFrame:
    """Three identical m5.large On-Demand rows, the first with commitment text."""
    return pl.DataFrame(
        {
            "product_code": ["AmazonEC2"] * 3,
            "usage_type": ["BoxUsage:m5.large"] * 3,
            "operation": ["RunInstances"] * 3,
            "pricing_unit": ["Hrs"] * 3,
            "rate": [0.096] * 3,
            "region": ["us-east-1"] * 3,
            "instance_type": ["m5.large"] * 3,
            "lb_type": [""] * 3,
            "product_storage_class": [None] * 3,
            "line_item_line_item_description": [
                "Reserved Instance usage for m5.large",
                None,
                None,
            ],
        },
        schema_overrides={"rate": pl.Float64, "product_storage_class": pl.String},
    )


def test_commitment_text_wins_and_generated_text_fills_the_rest() -> None:
    """An existing description is preserved; nulls get the generated wording."""
    result = _line_item_description_column(_description_frame())

    assert isinstance(result, pa.Array)
    assert result.type == pa.string()
    values = result.to_pylist()
    assert len(values) == 3
    assert values[0] == "Reserved Instance usage for m5.large"

    expected = describe_usage(
        product_code="AmazonEC2",
        usage_type="BoxUsage:m5.large",
        operation="RunInstances",
        pricing_unit="Hrs",
        rate=0.096,
        region="us-east-1",
        instance_type="m5.large",
    )
    assert expected == M5_ON_DEMAND_DESCRIPTION
    assert values[1] == expected
    assert values[2] == expected


def test_missing_commitment_column_generates_every_description() -> None:
    """Without the commitment column, every row takes the generated wording."""
    frame = _description_frame().drop("line_item_line_item_description")

    values = _line_item_description_column(frame).to_pylist()

    assert values == [M5_ON_DEMAND_DESCRIPTION] * 3
