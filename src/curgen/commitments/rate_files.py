"""The CSV files that hold Reserved Instance and Savings Plan rates.

AWS changes a tiny share of about a million rates between two price lists. A compressed table
hides that from git, which then stores the whole file again on every refresh. These files keep
one line per offering and one column per region instead, so git stores only the lines that
changed and a pull request shows them.

``pricing/commitments/<service>.<commitment_family>.csv`` has the offering's attributes first and
then one column per region. An empty cell means AWS does not sell the offering there. A cell holds:

- for a Savings Plan, the published discounted rate;
- for a Reserved Instance, ``<upfront fee>+<recurring hourly rate>``. The effective rate is not
  stored, because it follows from the two: see :func:`effective_rate`.

An attribute that is NULL for a whole file has no column. ``scripts/import_commitments_pricing.py``
writes the files, and only after reading them back and finding every rate it was given.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.csv as pa_csv

RI_FAMILY = "reserved_instance"

#: Term hours used to amortize a Reserved Instance's upfront fee.
TERM_HOURS = {"1yr": 8760, "3yr": 26280}

#: Decimal places the effective rate is rounded to.
RATE_DECIMALS = 10

#: Line order, and the first columns. Close variants of one offering sit on adjacent lines.
_LINE_KEY = (
    "offering_type",
    "instance_type",
    "engine",
    "operating_system",
    "tenancy",
    "deployment_option",
    "usage_component",
    "lease_contract_length",
    "purchase_option",
)

#: Attributes that describe an offering without identifying it.
_DETAILS = ("instance_family", "pricing_unit", "normalization_factor")

_ATTRIBUTES = (*_LINE_KEY, *_DETAILS)


def effective_rate(upfront_fee: float, recurring_hourly_rate: float, term: str) -> float:
    """The hourly rate of a Reserved Instance with its upfront fee spread over the term."""
    return round(recurring_hourly_rate + upfront_fee / TERM_HOURS[term], RATE_DECIMALS)


def _number(value: float) -> str:
    """The shortest text that reads back as exactly ``value``."""
    return repr(float(value)).removesuffix(".0")


def file_name(service: str, family: str) -> str:
    """The file that holds one service's rates of one commitment family."""
    return f"{service}.{family}.csv"


def write_rates(rows: Iterable[dict[str, Any]], directory: Path) -> list[Path]:
    """Write rate rows as one CSV file per service and commitment family.

    Args:
        rows: Rows with the columns ``pricing/aws_commitments.schema.json`` declares.
        directory: An existing directory to write into.

    Returns:
        The files written, sorted by name.
    """
    files: dict[str, dict[tuple[str, ...], dict[str, str]]] = {}
    for row in rows:
        family = row["commitment_family"]
        if family == RI_FAMILY:
            cell = f"{_number(row['upfront_fee'])}+{_number(row['recurring_hourly_rate'])}"
        else:
            cell = _number(row["effective_rate"])
        factor = row["normalization_factor"]
        line = (
            *("" if row[name] is None else row[name] for name in _ATTRIBUTES[:-1]),
            "" if factor is None else _number(factor),
        )
        lines = files.setdefault(file_name(row["service"], family), {})
        lines.setdefault(line, {})[row["region"]] = cell

    paths = []
    for name, lines in sorted(files.items()):
        used = [i for i in range(len(_ATTRIBUTES)) if any(line[i] for line in lines)]
        regions = sorted({region for cells in lines.values() for region in cells})
        path = directory / name
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow([*(_ATTRIBUTES[i] for i in used), *regions])
            for line, cells in sorted(lines.items()):
                writer.writerow([*(line[i] for i in used), *(cells.get(r, "") for r in regions)])
        paths.append(path)
    return paths


def read_rates(path: Path, region: str | None = None) -> Iterator[dict[str, Any]]:
    """Read the rate rows of one file, in the columns they were written from.

    Args:
        path: A file :func:`write_rates` wrote.
        region: Read only this region. A region the file does not cover has no rows.

    Yields:
        One row per rate, with NULL attributes as ``None``.
    """
    service, family = path.name.removesuffix(".csv").split(".")
    with path.open(newline="", encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    regions = [name for name in header if name not in _ATTRIBUTES]
    if region is not None:
        regions = [region] if region in regions else []
    if not regions:
        return
    attributes = [name for name in _ATTRIBUTES if name in header]
    columns = [*attributes, *regions]
    table = pa_csv.read_csv(
        path,
        convert_options=pa_csv.ConvertOptions(
            include_columns=columns,
            column_types=dict.fromkeys(columns, pa.string()),
            null_values=[""],
            strings_can_be_null=True,
        ),
    )
    values = {name: table.column(name).to_pylist() for name in columns}
    lines = []
    for i in range(table.num_rows):
        line: dict[str, Any] = {"commitment_family": family, "service": service}
        for name in _ATTRIBUTES:
            line[name] = values[name][i] if name in values else None
        factor = line["normalization_factor"]
        line["normalization_factor"] = None if factor is None else float(factor)
        lines.append(line)
    for name in regions:
        for line, cell in zip(lines, values[name], strict=True):
            if cell is None:
                continue
            row = {**line, "region": name, "upfront_fee": None, "recurring_hourly_rate": None}
            if family == RI_FAMILY:
                upfront, recurring = map(float, cell.split("+"))
                row["upfront_fee"], row["recurring_hourly_rate"] = upfront, recurring
                row["effective_rate"] = effective_rate(
                    upfront, recurring, line["lease_contract_length"]
                )
            else:
                row["effective_rate"] = float(cell)
            yield row
