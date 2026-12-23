"""The starter scenarios in ``scenarios/templates/`` must keep working as shipped.

Each template is run for real under ``--strict``, which exits 3 if an event matched
nothing, an action refused a resource, or a price fell back to a default. A template a
user copies and customizes should not start from a silently broken state.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from curgen import cli
from curgen.cli import run_simulation
from curgen.cur2_files import cur2_parquet_files
from curgen.templates import list_templates
from tests.test_anomaly_verification import (
    DELTA_ABS_TOL,
    DELTA_REL_TOL,
    _measure_anomaly,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "scenarios" / "templates"
TEMPLATES = sorted(p for p in TEMPLATES_DIR.glob("*.yaml") if p.name != "catalog.yaml")
ANOMALY_TESTBED = TEMPLATES_DIR / "anomaly_testbed.yaml"


@pytest.mark.parametrize("path", TEMPLATES, ids=[p.stem for p in TEMPLATES])
def test_template_runs_strict(path: Path, tmp_path: Path) -> None:
    """Exit 0 under --strict, with CUR parquet written and clean manifest diagnostics."""
    assert run_simulation(str(path), str(tmp_path), strict=True, quiet=True) == 0

    run_dirs = [m.parent for m in tmp_path.glob("*/manifest.json")]
    assert len(run_dirs) == 1, f"expected exactly one run directory in {tmp_path}"
    run_dir = run_dirs[0]
    assert cur2_parquet_files(run_dir), f"{path.name} wrote no CUR parquet"

    diagnostics = json.loads((run_dir / "manifest.json").read_text())["diagnostics"]
    assert not any(diagnostics.values()), f"{path.name} has diagnostics: {diagnostics}"


def _anomaly_names() -> list[str]:
    return [a["name"] for a in yaml.safe_load(ANOMALY_TESTBED.read_text())["anomalies"]]


@pytest.mark.parametrize("name", _anomaly_names())
def test_anomaly_testbed_deltas_match_reality(name: str, tmp_path: Path) -> None:
    """Each annotated cost_delta_per_hour equals what the anomaly actually moves."""
    anomaly = next(
        a for a in yaml.safe_load(ANOMALY_TESTBED.read_text())["anomalies"] if a["name"] == name
    )
    expected = anomaly["expected_detection"]["cost_delta_per_hour"]
    moved, before = _measure_anomaly(ANOMALY_TESTBED, name, tmp_path)
    assert before == pytest.approx(0.0, abs=1e-9)
    assert moved == pytest.approx(expected, rel=DELTA_REL_TOL, abs=DELTA_ABS_TOL), (
        f"{name} moved hourly cost by {moved:.6f}, annotated {expected}"
    )


# ---------------------------------------------------------------------------- curgen new


def test_catalog_lists_every_template_file() -> None:
    """A template missing from the catalog is invisible to ``curgen new``; the reverse breaks it."""
    assert TEMPLATES, f"no templates in {TEMPLATES_DIR}"
    assert sorted(t.file for t in list_templates()) == sorted(p.name for p in TEMPLATES)
    assert all(t.summary for t in list_templates())


def test_new_without_arguments_lists_templates(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["new"]) == 0
    out = capsys.readouterr().out
    for template in list_templates():
        assert template.name in out


def test_new_json_lists_templates(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["new", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [t["name"] for t in listed] == [t.name for t in list_templates()]


def test_new_copies_template_and_rewrites_its_run_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "mine.yaml"
    assert cli.main(["new", "rightsizing", str(dest)]) == 0
    text = dest.read_text(encoding="utf-8")
    assert "scenarios/templates/rightsizing.yaml" not in text
    assert f"--scenario {dest.as_posix()}" in text
    # Only comments changed: the copy is the same scenario.
    original = yaml.safe_load((TEMPLATES_DIR / "rightsizing.yaml").read_text(encoding="utf-8"))
    assert yaml.safe_load(text) == original
    assert f"--scenario {dest} --strict" in capsys.readouterr().out


def test_new_defaults_to_template_name_in_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["new", "blank"]) == 0
    assert (tmp_path / "blank.yaml").is_file()


def test_new_refuses_to_overwrite_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "mine.yaml"
    dest.write_text("keep me", encoding="utf-8")
    assert cli.main(["new", "blank", str(dest)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert dest.read_text(encoding="utf-8") == "keep me"
    assert cli.main(["new", "blank", str(dest), "--force"]) == 0
    assert dest.read_text(encoding="utf-8") != "keep me"


def test_new_rejects_a_directory_or_missing_parent(tmp_path: Path) -> None:
    assert cli.main(["new", "blank", str(tmp_path)]) == 1
    assert cli.main(["new", "blank", str(tmp_path / "nope" / "x.yaml")]) == 1


def test_new_unknown_template_suggests_a_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["new", "rightsizng", str(tmp_path / "x.yaml")]) == 2
    assert "Did you mean 'rightsizing'?" in capsys.readouterr().err
    assert not (tmp_path / "x.yaml").exists()


@pytest.mark.parametrize(
    ("command", "folder", "catalog"),
    [(["new"], "templates", "templates"), (["presets"], "presets", "presets")],
)
@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "catalog not found"),
        ("{", "malformed"),
        ("other: []", "malformed"),
        ("KEY:\n  - {file: a.yaml}", "malformed"),
    ],
    ids=["missing", "bad-yaml", "wrong-key", "unnamed-entry"],
)
def test_broken_catalog_is_an_error_not_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    folder: str,
    catalog: str,
    content: str | None,
    message: str,
) -> None:
    """``CURGEN_DATA_DIR`` can point at a data directory of the user's own."""
    directory = tmp_path / "scenarios" / folder
    directory.mkdir(parents=True)
    if content is not None:
        (directory / "catalog.yaml").write_text(content.replace("KEY", catalog))
    monkeypatch.setenv("CURGEN_DATA_DIR", str(tmp_path))
    assert cli.main(command) == 1
    assert message in capsys.readouterr().err


def test_catalog_entry_pointing_at_a_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for folder in ("templates", "presets"):
        directory = tmp_path / "scenarios" / folder
        directory.mkdir(parents=True)
        (directory / "catalog.yaml").write_text(f"{folder}: [{{name: gone, file: gone.yaml}}]")
    monkeypatch.setenv("CURGEN_DATA_DIR", str(tmp_path))
    assert cli.main(["new", "gone", str(tmp_path / "copy.yaml")]) == 1
    assert "gone.yaml" in capsys.readouterr().err
    assert cli.main(["run", "--preset", "gone", "--output", str(tmp_path / "out")]) != 0
    assert "gone.yaml" in capsys.readouterr().err
