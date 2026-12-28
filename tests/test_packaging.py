"""Guard the packaging configuration.

The library reads pricing, schemas and scenarios that live at the repository root. In a
wheel they exist only if ``pyproject.toml`` force-includes them, and the rest of the suite
runs from a checkout, so it cannot notice a file missing from the package.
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

    def test_every_resolved_path_is_force_included(self, pyproject: dict[str, object]) -> None:
        """Each path the library opens lands where `curgen.data` looks in an installed wheel."""
        include = _force_include(pyproject)
        for path in (
            data.PRICING_JSON,
            data.COMMITMENTS_RATES_DIR,
            data.COMMITMENTS_PROVENANCE_JSON,
            data.COMMITMENTS_SCHEMA_JSON,
            data.CUR2_COLUMNS_JSON,
            data.FOCUS_V1_2_COLUMNS_JSON,
            data.FOCUS_V1_4_COLUMNS_JSON,
            data.FOCUS_V1_5_COLUMNS_JSON,
            data.data_root() / "scenarios",
        ):
            source = path.relative_to(data.data_root()).as_posix()
            assert include.get(source) == f"curgen/_data/{source}"
            assert (REPO_ROOT / source).exists()

    def test_sdist_ships_data_too(self, pyproject: dict[str, object]) -> None:
        """Building a wheel from the sdist must find the same data files."""
        sdist = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]  # type: ignore[index]
        assert {"/pricing", "/schemas", "/scenarios", "/src"} <= set(sdist["include"])


class TestDataResolution:
    """`curgen.data` must find data in both layouts."""

    def test_missing_data_names_only_absent_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert data.missing_data() == []
        absent = tmp_path / "aws_pricing.json"
        monkeypatch.setattr(data, "PRICING_JSON", absent)
        assert data.missing_data() == [absent]

    def test_env_var_overrides_resolution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """CURGEN_DATA_DIR wins, so a test or odd install can point elsewhere."""
        (tmp_path / "pricing").mkdir()
        (tmp_path / "schemas").mkdir()
        monkeypatch.setenv(data.DATA_DIR_ENV_VAR, str(tmp_path))
        assert data.data_root() == tmp_path

    def test_example_scenario_resolves_a_shipped_file(self) -> None:
        path = data.example_scenario("teaching", "cost_change_detection.yaml")
        assert path == data.data_root() / "scenarios" / "teaching" / "cost_change_detection.yaml"
        assert path.is_file()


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
