"""End-to-end regression coverage for None-valued billing-key slots.

The bug (a ``TypeError`` from ``int(None)`` in ``get_interval_cur_metadata``'s
EBS/RDS branches, see ``src/curgen/expansion.py``) was only reachable through
real archetype scenarios that create EBS volumes without provisioned IOPS
(e.g. gp2) or RDS instances without provisioned IOPS. The existing CUR 2.0
reconciliation fixture (``tests/conftest.py``'s ``cur2_run``) only exercises
``cost_change_detection.yaml``, which never hit this path -- so this file
runs a real ``FluxDirector`` simulation against the archetype scenarios that
did, with ``CUR2Observer`` attached, following the same construction pattern
as ``cur2_run``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios" / "archetypes"


@pytest.mark.parametrize(
    "scenario_filename",
    ["saas_startup.yaml", "mid_size_saas.yaml"],
)
def test_archetype_scenario_runs_end_to_end_with_cur2(
    scenario_filename: str, tmp_path: Path
) -> None:
    """A real director run with CUR2Observer must not raise and must emit a
    non-empty CUR 2.0 Parquet file, for scenarios that create resources with
    None-valued iops/throughput (e.g. gp2 EBS volumes)."""
    scenario_path = SCENARIOS_DIR / scenario_filename
    output_dir = tmp_path / scenario_path.stem
    scenario = load_scenario(str(scenario_path))

    director = FluxDirector(scenario=scenario, output_dir=output_dir)

    cur2_observer = CUR2Observer(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
    )
    ground_truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )
    director.add_observer(cur2_observer)
    director.add_observer(ground_truth_observer)

    director.run()

    parquet_paths = cur2_parquet_files(output_dir)
    assert parquet_paths, f"CUR 2.0 run produced no Parquet under {output_dir}"
    assert all(path.stat().st_size > 0 for path in parquet_paths)
