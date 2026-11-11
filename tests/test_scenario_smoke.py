"""Full scenario smoke tests for archetype scenarios.

Runs both saas_startup and mid_size_saas scenarios end-to-end and verifies
output structure, directory layout, and CUR content.

Marked @pytest.mark.slow -- excluded from regular test runs.
Run with: uv run pytest tests/test_scenario_smoke.py -v -m slow
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CURGEN_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = CURGEN_ROOT / "scenarios" / "archetypes"

SAAS_STARTUP_YAML = SCENARIOS_DIR / "saas_startup.yaml"
MID_SIZE_SAAS_YAML = SCENARIOS_DIR / "mid_size_saas.yaml"

EXPECTED_SUBDIRS = {"cur2", "ground_truth"}
EXPECTED_MANIFEST_FIELDS = {
    "start_time",
    "end_time",
    "duration_hours",
    "total_resources_created",
    "seed",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_inner_dir(output_root: Path) -> Path:
    """Find the inner timestamped directory produced by curgen."""
    candidates = [d for d in output_root.iterdir() if d.is_dir() and (d / "manifest.json").exists()]
    if not candidates:
        # output_root itself might be the inner dir
        if (output_root / "manifest.json").exists():
            return output_root
        raise FileNotFoundError(
            f"No manifest.json found under {output_root}. "
            f"Contents: {[p.name for p in output_root.iterdir()]}"
        )
    # Return the most recently created
    return max(candidates, key=lambda d: d.stat().st_mtime)


def _dir_has_files(d: Path) -> bool:
    """Return True if directory exists and contains at least one file (recursively)."""
    if not d.is_dir():
        return False
    return any(d.rglob("*"))


# ---------------------------------------------------------------------------
# Session-scoped fixtures for data generation (expensive, run once)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def saas_startup_output():
    """Generate the saas_startup scenario and return the inner output directory."""
    with tempfile.TemporaryDirectory(prefix="b6_saas_startup_") as tmpdir:
        output_root = Path(tmpdir)
        result = subprocess.run(
            [
                "uv",
                "run",
                "curgen",
                "run",
                f"--scenario={SAAS_STARTUP_YAML}",
                f"--output={output_root}",
            ],
            cwd=str(CURGEN_ROOT),
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert result.returncode == 0, (
            f"saas_startup generation failed (rc={result.returncode}).\n"
            f"STDOUT:\n{result.stdout[-2000:]}\n"
            f"STDERR:\n{result.stderr[-2000:]}"
        )
        inner = _find_inner_dir(output_root)
        yield inner


@pytest.fixture(scope="session")
def mid_size_saas_output():
    """Generate the mid_size_saas scenario and return the inner output directory."""
    with tempfile.TemporaryDirectory(prefix="b6_mid_size_saas_") as tmpdir:
        output_root = Path(tmpdir)
        result = subprocess.run(
            [
                "uv",
                "run",
                "curgen",
                "run",
                f"--scenario={MID_SIZE_SAAS_YAML}",
                f"--output={output_root}",
            ],
            cwd=str(CURGEN_ROOT),
            capture_output=True,
            text=True,
            timeout=600,
        )
        assert result.returncode == 0, (
            f"mid_size_saas generation failed (rc={result.returncode}).\n"
            f"STDOUT:\n{result.stdout[-2000:]}\n"
            f"STDERR:\n{result.stderr[-2000:]}"
        )
        inner = _find_inner_dir(output_root)
        yield inner


# ===================================================================
# 1. saas_startup output structure
# ===================================================================


@pytest.mark.slow
class TestSaasStartupOutputStructure:
    """Verify saas_startup generates correct output structure."""

    def test_required_subdirectories_exist(self, saas_startup_output: Path) -> None:
        actual = {d.name for d in saas_startup_output.iterdir() if d.is_dir()}
        missing = EXPECTED_SUBDIRS - actual
        assert not missing, f"Missing subdirectories: {missing}"

    def test_manifest_exists_and_valid(self, saas_startup_output: Path) -> None:
        manifest_path = saas_startup_output / "manifest.json"
        assert manifest_path.exists(), "manifest.json missing"
        manifest = json.loads(manifest_path.read_text())
        missing_fields = EXPECTED_MANIFEST_FIELDS - set(manifest.keys())
        assert not missing_fields, f"Manifest missing fields: {missing_fields}"

    def test_manifest_scenario_metadata(self, saas_startup_output: Path) -> None:
        manifest = json.loads((saas_startup_output / "manifest.json").read_text())
        assert manifest["duration_hours"] == 336, (
            f"Expected 336 hours (14 days), got {manifest['duration_hours']}"
        )
        assert manifest["seed"] == 42

    def test_cur_has_files(self, saas_startup_output: Path) -> None:
        assert _dir_has_files(saas_startup_output / "cur2"), "cur2/ directory is empty"

    def test_ground_truth_has_files(self, saas_startup_output: Path) -> None:
        assert _dir_has_files(saas_startup_output / "ground_truth"), (
            "ground_truth/ directory is empty"
        )


# ===================================================================
# 2. mid_size_saas output structure
# ===================================================================


@pytest.mark.slow
class TestMidSizeSaasOutputStructure:
    """Verify mid_size_saas generates correct output structure."""

    def test_required_subdirectories_exist(self, mid_size_saas_output: Path) -> None:
        actual = {d.name for d in mid_size_saas_output.iterdir() if d.is_dir()}
        missing = EXPECTED_SUBDIRS - actual
        assert not missing, f"Missing subdirectories: {missing}"

    def test_manifest_exists_and_valid(self, mid_size_saas_output: Path) -> None:
        manifest_path = mid_size_saas_output / "manifest.json"
        assert manifest_path.exists(), "manifest.json missing"
        manifest = json.loads(manifest_path.read_text())
        missing_fields = EXPECTED_MANIFEST_FIELDS - set(manifest.keys())
        assert not missing_fields, f"Manifest missing fields: {missing_fields}"

    def test_manifest_scenario_metadata(self, mid_size_saas_output: Path) -> None:
        manifest = json.loads((mid_size_saas_output / "manifest.json").read_text())
        assert manifest["duration_hours"] == 720, (
            f"Expected 720 hours (30 days), got {manifest['duration_hours']}"
        )
        assert manifest["seed"] == 42

    def test_resource_count_is_large(self, mid_size_saas_output: Path) -> None:
        """Mid-size SaaS should create 200+ resources (baseline ~250)."""
        manifest = json.loads((mid_size_saas_output / "manifest.json").read_text())
        total = manifest.get("total_resources_created", 0)
        assert total >= 200, f"Expected >=200 total resources for mid_size_saas, got {total}"

    def test_cur_has_files(self, mid_size_saas_output: Path) -> None:
        assert _dir_has_files(mid_size_saas_output / "cur2"), "cur2/ directory is empty"

    def test_ground_truth_has_files(self, mid_size_saas_output: Path) -> None:
        assert _dir_has_files(mid_size_saas_output / "ground_truth"), (
            "ground_truth/ directory is empty"
        )


# ===================================================================
# 3. CUR content spot-check
# ===================================================================


@pytest.mark.slow
class TestMidSizeSaasCurContent:
    """Spot-check CUR content for mid_size_saas."""

    def test_mid_size_has_multi_service_resources(self, mid_size_saas_output: Path) -> None:
        """Verify CUR contains multiple service types (not just EC2)."""
        table = read_cur2_table(mid_size_saas_output, columns=["line_item_product_code"])
        product_codes = {val for val in table.column("line_item_product_code").to_pylist() if val}

        assert len(product_codes) >= 2, (
            f"Expected multiple service types in CUR, got: {product_codes}"
        )
        assert "AmazonEC2" in product_codes, (
            f"Expected AmazonEC2 in CUR product codes, got: {product_codes}"
        )
