"""Shared FOCUS test support: the scenario runner and the v1.4 allowed values.

Scenarios run through ``curgen run --focus`` in a subprocess, exactly as a user
runs them. A plain ``--focus`` writes the latest spec version, v1.5.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa

from curgen.focus_files import focus_parquet_files, read_focus_table

PROJECT_ROOT = Path(__file__).parent.parent
FOCUS_FILENAME = "curgen-focus-v1_5.zstd.parquet"

FULL_LIFECYCLE_SCENARIO = PROJECT_ROOT / "scenarios" / "teaching" / "full_lifecycle_test.yaml"
CONSOLIDATED_BILLING_SCENARIO = (
    PROJECT_ROOT / "scenarios" / "teaching" / "consolidated_billing.yaml"
)

SCENARIOS: dict[str, Path] = {
    "full_lifecycle": FULL_LIFECYCLE_SCENARIO,
    "consolidated_billing": CONSOLIDATED_BILLING_SCENARIO,
}


# FOCUS v1.4 ServiceCategory allowed values.
SERVICE_CATEGORIES = frozenset(
    {
        "AI and Machine Learning",
        "Analytics",
        "Business Applications",
        "Compute",
        "Databases",
        "Developer Tools",
        "Identity",
        "Integration",
        "Internet of Things",
        "Management and Governance",
        "Media",
        "Migration",
        "Mobile",
        "Networking",
        "Security",
        "Storage",
        "Web",
        "Other",
    }
)

# Category-specific ServiceSubcategory allowed values. Only the categories
# CURGen emits today are enumerated; a category outside this map fails the
# pairing test rather than silently accepting an unchecked subcategory.
SERVICE_SUBCATEGORIES: dict[str, frozenset[str]] = {
    "AI and Machine Learning": frozenset(
        {
            "AI Platforms",
            "Bots",
            "Generative AI",
            "Machine Learning",
            "Natural Language Processing",
            "Other (AI and Machine Learning)",
        }
    ),
    "Analytics": frozenset(
        {
            "Analytics Platforms",
            "Business Intelligence",
            "Data Processing",
            "Search",
            "Streaming Analytics",
            "Other (Analytics)",
        }
    ),
    "Compute": frozenset(
        {
            "Containers",
            "End User Computing",
            "Quantum Compute",
            "Serverless Compute",
            "Virtual Machines",
            "Other (Compute)",
        }
    ),
    "Databases": frozenset(
        {
            "Caching",
            "Data Warehouses",
            "Ledger Databases",
            "NoSQL Databases",
            "Relational Databases",
            "Time Series Databases",
            "Other (Databases)",
        }
    ),
    "Integration": frozenset(
        {
            "API Management",
            "Messaging",
            "Workflow Orchestration",
            "Other (Integration)",
        }
    ),
    "Management and Governance": frozenset(
        {
            "Architecture",
            "Compliance",
            "Cost Management",
            "Data Governance",
            "Disaster Recovery",
            "Endpoint Management",
            "Observability",
            "Support",
            "Other (Management and Governance)",
        }
    ),
    "Networking": frozenset(
        {
            "Application Networking",
            "Content Delivery",
            "Network Connectivity",
            "Network Infrastructure",
            "Network Routing",
            "Network Security",
            "Other (Networking)",
        }
    ),
    "Security": frozenset(
        {
            "Secret Management",
            "Security Posture Management",
            "Threat Detection and Response",
            "Other (Security)",
        }
    ),
    "Storage": frozenset(
        {
            "Backup Storage",
            "Block Storage",
            "File Storage",
            "Object Storage",
            "Storage Platforms",
            "Other (Storage)",
        }
    ),
    "Other": frozenset({"Other (Other)"}),
}


@dataclass(frozen=True)
class FocusDataset:
    """FOCUS Parquet from one scenario run: the Arrow table plus Python rows."""

    table: pa.Table
    rows: list[dict[str, Any]]

    @property
    def column_names(self) -> list[str]:
        """Column order as emitted in the Parquet file."""
        return self.table.schema.names


def run_focus_scenario(scenario: Path, output_dir: Path, *extra: str) -> Path:
    """Run one scenario with ``--focus`` and return the timestamped run directory.

    Args:
        scenario: Scenario YAML to simulate.
        output_dir: Directory that receives the timestamped run directory.
        *extra: Extra CLI arguments, e.g. ``--focus-version 1.4``.

    Returns:
        The single run directory created under ``output_dir``.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(scenario),
            "--output",
            str(output_dir),
            "--no-ground-truth",
            "--focus",
            *extra,
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [entry for entry in output_dir.iterdir() if entry.is_dir()]
    return run_dir


def read_focus_dataset(run_dir: Path) -> FocusDataset:
    """Read a run's FOCUS Parquet partitions into an Arrow table and Python rows.

    Args:
        run_dir: Timestamped run directory returned by :func:`run_focus_scenario`.

    Returns:
        The emitted table (every monthly partition concatenated) together with
        its ``to_pylist()`` representation.
    """
    files = focus_parquet_files(run_dir)
    assert files, "run produced no FOCUS Parquet partitions"
    assert all(path.name == FOCUS_FILENAME for path in files), files
    table = read_focus_table(run_dir)
    return FocusDataset(table=table, rows=table.to_pylist())
