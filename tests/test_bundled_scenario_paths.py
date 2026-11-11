"""``scenarios/...`` paths resolve to the bundled examples when the file is not local.

An installed CLI has no repository checkout, so the documented commands such as
``curgen run --scenario scenarios/archetypes/saas_startup.yaml`` must find the copy
shipped inside the package.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.scenario import load_scenario

REPO_SCENARIOS = Path(__file__).parent.parent / "scenarios"
EXAMPLE = "scenarios/teaching/cost_change_detection.yaml"


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data root holding one example, and a working directory with no scenarios/."""
    data = tmp_path / "data"
    target = data / EXAMPLE
    target.parent.mkdir(parents=True)
    target.write_text((REPO_SCENARIOS / "teaching" / "cost_change_detection.yaml").read_text())
    monkeypatch.setenv("CURGEN_DATA_DIR", str(data))
    workdir = tmp_path / "elsewhere"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    return workdir


@pytest.mark.usefixtures("bundle")
def test_falls_back_to_bundled_example() -> None:
    assert load_scenario(EXAMPLE).seed == 42


def test_local_file_wins_over_bundled(bundle: Path) -> None:
    local = bundle / EXAMPLE
    local.parent.mkdir(parents=True)
    text = (REPO_SCENARIOS / "teaching" / "cost_change_detection.yaml").read_text()
    local.write_text(text.replace("seed: 42", "seed: 7", 1))
    assert load_scenario(EXAMPLE).seed == 7


@pytest.mark.usefixtures("bundle")
def test_other_missing_paths_still_fail() -> None:
    with pytest.raises(FileNotFoundError, match="my_scenario.yaml"):
        load_scenario("my_scenario.yaml")
    with pytest.raises(FileNotFoundError):
        load_scenario("scenarios/teaching/does_not_exist.yaml")
