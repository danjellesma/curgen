"""Guard the packaging configuration.

The bug these tests exist for: `pricing/aws_pricing.json` and `schemas/*.json` live at the
repository root, and the library used to locate them by walking two directories up from
`__file__`. That works in a git checkout and nowhere else, so `pip install curgen` produced a
wheel that raised `FileNotFoundError` from inside `PricingLoader.__init__` on first use — a
broken release that no test caught, because the whole suite runs from a checkout.

The fix routes every lookup through `curgen.data` and force-includes the data into the wheel.
These tests assert the packaging config still matches what `curgen.data` expects, so dropping a
line from `pyproject.toml` fails here rather than in a user's virtualenv.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from curgen import data

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"


@pytest.fixture(scope="module")
def pyproject() -> dict[str, object]:
    """Parsed pyproject.toml."""
    return tomllib.loads(PYPROJECT.read_text())


def _force_include(pyproject: dict[str, object]) -> dict[str, str]:
    wheel = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]  # type: ignore[index]
    return wheel["force-include"]  # type: ignore[index,return-value]


class TestWheelShipsBundledData:
    """Everything `curgen.data` resolves must be in the wheel."""

    def test_force_include_covers_every_data_file(self, pyproject: dict[str, object]) -> None:
        """Each required data file must be force-included under curgen/_data/."""
        include = _force_include(pyproject)
        for source in (
            "pricing/aws_pricing.json",
            "pricing/aws_commitments.parquet",
            "pricing/aws_commitments_provenance.json",
            "pricing/aws_commitments.schema.json",
            "schemas/cur2_columns.json",
            "schemas/focus_v1_4_columns.json",
            "schemas/focus_v1_5_columns.json",
        ):
            assert source in include, (
                f"{source} is not force-included into the wheel. Without it, "
                f"`pip install curgen` fails at runtime with FileNotFoundError."
            )
            assert include[source].startswith("curgen/_data/"), (
                f"{source} must land under curgen/_data/, not {include[source]!r} — "
                f"curgen.data looks there first."
            )

    def test_examples_are_shipped(self, pyproject: dict[str, object]) -> None:
        """Example scenarios ship, so an installed CLI has something to run."""
        include = _force_include(pyproject)
        assert include.get("scenarios") == "curgen/_data/scenarios"

    def test_every_force_include_source_exists(self, pyproject: dict[str, object]) -> None:
        """A force-include pointing at a missing path fails the build confusingly."""
        for source in _force_include(pyproject):
            assert (REPO_ROOT / source).exists(), f"force-include source missing: {source}"

    def test_sdist_ships_data_too(self, pyproject: dict[str, object]) -> None:
        """Building a wheel from the sdist must find the same data files."""
        sdist = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]  # type: ignore[index]
        for needed in ("/pricing", "/schemas", "/scenarios", "/src"):
            assert needed in sdist["include"], f"sdist include is missing {needed}"  # type: ignore[index]


class TestCommitmentPricingPaths:
    """The commitments table, provenance, and schema ship together in the wheel."""

    def test_commitment_artifacts_are_declared_and_packaged(
        self, pyproject: dict[str, object]
    ) -> None:
        """Parquet table, provenance sidecar, and schema all exist and are force-included."""
        include = _force_include(pyproject)
        for path, source in (
            (data.COMMITMENTS_PRICING_PARQUET, "pricing/aws_commitments.parquet"),
            (data.COMMITMENTS_PROVENANCE_JSON, "pricing/aws_commitments_provenance.json"),
            (data.COMMITMENTS_SCHEMA_JSON, "pricing/aws_commitments.schema.json"),
        ):
            assert path.is_file(), f"{source} is missing on disk."
            expected_dest = f"curgen/_data/{source}"
            assert include.get(source) == expected_dest, (
                f"{source} must land at {expected_dest!r}, not {include.get(source)!r}."
            )
            assert path not in data.missing_data(), f"{source} reported missing by missing_data()."


class TestDataResolution:
    """`curgen.data` must find data in both layouts."""

    def test_required_data_is_present(self) -> None:
        """No required data file is missing in this environment."""
        assert data.missing_data() == [], f"missing bundled data: {data.missing_data()}"

    def test_env_var_overrides_resolution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """CURGEN_DATA_DIR wins, so a test or odd install can point elsewhere."""
        (tmp_path / "pricing").mkdir()
        (tmp_path / "schemas").mkdir()
        monkeypatch.setenv(data.DATA_DIR_ENV_VAR, str(tmp_path))
        assert data.data_root() == tmp_path

    def test_example_scenario_paths_are_scenarios_only(self) -> None:
        """example_scenario() must stay inside the scenarios dir."""
        path = data.example_scenario("teaching", "cost_change_detection.yaml")
        assert path.parent.name == "teaching"
        assert path.name.endswith(".yaml")


class TestTypingMarker:
    """The `Typing :: Typed` classifier is only true with a py.typed marker."""

    def test_py_typed_exists_and_is_packaged(self, pyproject: dict[str, object]) -> None:
        marker = REPO_ROOT / "src" / "curgen" / "py.typed"
        assert marker.is_file(), (
            "src/curgen/py.typed is missing but pyproject declares "
            "'Typing :: Typed'. Either add the marker or drop the classifier."
        )
        assert "Typing :: Typed" in pyproject["project"]["classifiers"]  # type: ignore[index]

    def test_build_backend_is_pinned(self, pyproject: dict[str, object]) -> None:
        """hatchling >= 1.27 is required for the PEP 639 `license = "Apache-2.0"` form."""
        requires = pyproject["build-system"]["requires"]  # type: ignore[index]
        assert any("hatchling>=1.27" in str(r) for r in requires), (
            f"build-system.requires is {requires}; pin hatchling>=1.27 or the SPDX "
            f"license string may resolve to a backend too old to understand it."
        )

    def test_license_file_is_declared_and_present(self, pyproject: dict[str, object]) -> None:
        """license-files must point at a file that exists, or the wheel has no licence."""
        declared = pyproject["project"]["license-files"]  # type: ignore[index]
        assert declared, "project.license-files is not set; relying on an implicit default"
        for rel in declared:
            assert (REPO_ROOT / rel).is_file(), f"declared licence file missing: {rel}"
