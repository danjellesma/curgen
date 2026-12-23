"""Tests for ``curgen score`` and the scoring module."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from curgen import cli
from curgen.director import FluxDirector
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario, resolve_payer_account_ids
from curgen.score import (
    EXIT_SCORE_THRESHOLD,
    Finding,
    ScoreError,
    load_findings,
    score_run,
)

ROOT = Path(__file__).resolve().parent.parent
SAAS_STARTUP = ROOT / "scenarios" / "archetypes" / "saas_startup.yaml"


def _observed(
    *,
    status: str = "fired",
    first_change_at: str | None = "2024-01-01T00:00:00Z",
    services: list[str] | None = None,
    product_codes: list[str] | None = None,
    account_ids: list[str] | None = None,
    resource_ids: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "first_change_at": first_change_at,
        "services": services if services is not None else ["ec2"],
        "product_codes": product_codes if product_codes is not None else ["AmazonEC2"],
        "account_ids": account_ids if account_ids is not None else ["111122223333"],
        "resource_ids": resource_ids if resource_ids is not None else ["i-0001"],
    }


def _anomaly(
    name: str,
    observed: dict[str, Any],
    *,
    day: int = 0,
    hour: int = 0,
    sim_hour: int | None = None,
    expected_service: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "day": day,
        "hour": hour,
        "sim_hour": sim_hour if sim_hour is not None else day * 24 + hour,
        "observed": observed,
    }
    if expected_service is not None:
        entry["expected_detection"] = {
            "cost_delta_per_hour": 1.0,
            "explanation": "test",
            "affected_service": expected_service,
            "affected_team": None,
        }
    return entry


def _write_run(
    tmp_path: Path,
    anomalies: list[dict[str, Any]],
    *,
    manifest_start: str | None = "2024-01-01T00:00:00",
) -> Path:
    run_dir = tmp_path / "run"
    gt_dir = run_dir / "ground_truth"
    gt_dir.mkdir(parents=True, exist_ok=True)
    (gt_dir / "anomalies.json").write_text(json.dumps(anomalies, indent=2), encoding="utf-8")
    if manifest_start is not None:
        (run_dir / "manifest.json").write_text(
            json.dumps({"start_time": manifest_start}), encoding="utf-8"
        )
    return run_dir


def _write_findings(tmp_path: Path, name: str, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return path


def _json_rows(tmp_path: Path, rows: list[dict[str, Any]], name: str = "findings.json") -> Path:
    return _write_findings(tmp_path, name, rows)


@pytest.fixture
def one_run(tmp_path: Path) -> Path:
    return _write_run(tmp_path, [_anomaly("anomaly_a", _observed())])


# ---------------------------------------------------------------------------
# Findings loading
# ---------------------------------------------------------------------------


def test_load_findings_json_and_csv_identically(tmp_path: Path) -> None:
    json_path = tmp_path / "findings.JSON"
    json_path.write_text(
        json.dumps(
            [
                {
                    "timestamp": "2024-01-01T02:00:00Z",
                    "service": "ec2",
                    "account_id": "111122223333",
                    "resource_id": "i-0001",
                    "extra": "ignored",
                },
                {"timestamp": "2024-01-02"},
            ]
        ),
        encoding="utf-8",
    )
    csv_path = tmp_path / "findings.CSV"
    csv_path.write_text(
        "timestamp,service,account_id,resource_id,extra\n"
        "2024-01-01T02:00:00Z,ec2,111122223333,i-0001,ignored\n"
        "2024-01-02,,,,\n",
        encoding="utf-8",
    )
    from_json = load_findings(json_path)
    from_csv = load_findings(csv_path)
    assert [finding.timestamp for finding in from_json] == [
        finding.timestamp for finding in from_csv
    ]
    assert [finding.date_only for finding in from_json] == [False, True]
    assert from_json == from_csv
    assert from_json[0] == Finding(
        timestamp=from_json[0].timestamp,
        date_only=False,
        service="ec2",
        account_id="111122223333",
        resource_id="i-0001",
    )
    assert from_json[1].service is None


def test_load_findings_rejects_bad_extension_and_missing_file(tmp_path: Path) -> None:
    bad = tmp_path / "findings.txt"
    bad.write_text("timestamp\n", encoding="utf-8")
    with pytest.raises(ScoreError, match="Unsupported findings file extension"):
        load_findings(bad)
    with pytest.raises(ScoreError, match="Findings file not found"):
        load_findings(tmp_path / "missing.json")


def test_load_findings_malformed_json_row_names_row_field_and_value(tmp_path: Path) -> None:
    path = _json_rows(
        tmp_path,
        [
            {"timestamp": "2024-01-01T00:00:00Z"},
            {"timestamp": "not-a-date"},
        ],
    )
    with pytest.raises(ScoreError) as exc_info:
        load_findings(path)
    message = str(exc_info.value)
    assert "row 2" in message
    assert "timestamp" in message
    assert "not-a-date" in message


def test_load_findings_malformed_csv_row_names_row_field_and_value(tmp_path: Path) -> None:
    path = tmp_path / "findings.csv"
    path.write_text(
        "timestamp,service\n2024-01-01T00:00:00Z,ec2\nbad-time,ec2\n",
        encoding="utf-8",
    )
    with pytest.raises(ScoreError) as exc_info:
        load_findings(path)
    message = str(exc_info.value)
    assert "row 3" in message
    assert "timestamp" in message
    assert "bad-time" in message


def test_load_findings_missing_timestamp_and_non_string_field(tmp_path: Path) -> None:
    missing = _json_rows(tmp_path, [{"service": "ec2"}], "missing.json")
    with pytest.raises(ScoreError, match="row 1.*timestamp"):
        load_findings(missing)
    non_string = _json_rows(tmp_path, [{"timestamp": "2024-01-01", "service": 4}], "bad.json")
    with pytest.raises(ScoreError, match="row 1.*service.*4"):
        load_findings(non_string)


# ---------------------------------------------------------------------------
# Matching rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("service", ["nat_gateway", "NAT-GATEWAY", "natgateway", "AmazonEC2"])
def test_service_matching_short_name_and_product_code(tmp_path: Path, service: str) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "nat",
                _observed(
                    first_change_at="2024-01-01T00:00:00Z",
                    services=["nat_gateway"],
                    product_codes=["AmazonEC2"],
                ),
            )
        ],
    )
    findings = _json_rows(
        tmp_path,
        [{"timestamp": "2024-01-01T03:00:00Z", "service": service}],
    )
    report = score_run(run, findings)
    assert report.detected == 1
    assert report.false_positives == 0
    assert report.anomalies[0].hours_to_detect == pytest.approx(3.0)


def test_service_account_and_resource_mismatches_are_false_positives(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("ec2", _observed())])
    for index, fields in enumerate(
        (
            {"service": "rds"},
            {"account_id": "999999999999"},
            {"resource_id": "i-other"},
        ),
        start=1,
    ):
        findings = _json_rows(
            tmp_path, [{"timestamp": "2024-01-01T01:00:00Z", **fields}], f"mismatch{index}.json"
        )
        report = score_run(run, findings)
        assert report.detected == 0
        assert report.missed == 1
        assert report.false_positives == 1


def test_service_account_and_resource_agreement(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "ec2",
                _observed(
                    services=["ec2"],
                    product_codes=["AmazonEC2"],
                    account_ids=["111122223333"],
                    resource_ids=["i-0001", "i-0002"],
                ),
            )
        ],
    )
    findings = _json_rows(
        tmp_path,
        [
            {
                "timestamp": "2024-01-01T01:00:00Z",
                "service": "EC2",
                "account_id": "111122223333",
                "resource_id": "i-0002",
            }
        ],
    )
    report = score_run(run, findings)
    assert report.detected == 1
    assert report.false_positives == 0


def test_finding_matching_multiple_anomalies_credits_most_recent_start(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly("earlier", _observed(first_change_at="2024-01-01T00:00:00Z")),
            _anomaly("later", _observed(first_change_at="2024-01-01T06:00:00Z")),
        ],
    )
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T07:00:00Z"}])
    report = score_run(run, findings)
    by_name = {item.name: item for item in report.anomalies}
    assert by_name["earlier"].status == "missed"
    assert by_name["earlier"].hours_to_detect is None
    assert by_name["later"].status == "detected"
    assert by_name["later"].hours_to_detect == pytest.approx(1.0)
    assert report.detected == 1
    assert report.missed == 1


def test_duplicate_findings_are_not_false_positives_or_precision_hits(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("one", _observed())])
    findings = _json_rows(
        tmp_path,
        [
            {"timestamp": "2024-01-01T01:00:00Z"},
            {"timestamp": "2024-01-01T02:00:00Z"},
        ],
    )
    report = score_run(run, findings)
    assert report.detected == 1
    assert report.duplicates == 1
    assert report.false_positives == 0
    assert report.precision == 1.0
    assert report.anomalies[0].hours_to_detect == pytest.approx(1.0)


def test_finding_outside_window_is_missed_and_false_positive(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("one", _observed())])
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-02T00:00:00Z"}])
    report = score_run(run, findings)
    assert report.anomalies[0].status == "missed"
    assert report.false_positives == 1
    assert report.recall == 0.0
    assert report.precision == 0.0
    assert report.f1 is None


def test_not_fired_listed_never_missed_and_matching_it_is_false_positive(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "never",
                _observed(
                    status="not_fired",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
                sim_hour=0,
            )
        ],
        manifest_start=None,
    )
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T00:00:00Z"}])
    report = score_run(run, findings)
    assert report.anomalies[0].name == "never"
    assert report.anomalies[0].status == "not_fired"
    assert report.anomalies[0].hours_to_detect is None
    assert report.missed == 0
    assert report.not_fired == 1
    assert report.false_positives == 1


# ---------------------------------------------------------------------------
# Timing: date-only, window edges, override
# ---------------------------------------------------------------------------


def test_date_only_findings_use_utc_day_overlap_and_hours(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "midday",
                _observed(first_change_at="2024-03-06T12:00:00Z"),
            )
        ],
    )
    same_day = _json_rows(tmp_path, [{"timestamp": "2024-03-06"}], "same.json")
    report = score_run(run, same_day)
    assert report.anomalies[0].status == "detected"
    assert report.anomalies[0].hours_to_detect == 0.0

    next_day = _json_rows(tmp_path, [{"timestamp": "2024-03-07"}], "next.json")
    report = score_run(run, next_day)
    assert report.anomalies[0].status == "detected"
    assert report.anomalies[0].hours_to_detect == pytest.approx(12.0)

    too_late = _json_rows(tmp_path, [{"timestamp": "2024-03-08"}], "late.json")
    report = score_run(run, too_late)
    assert report.anomalies[0].status == "missed"
    assert report.false_positives == 1


def test_window_edges_start_inclusive_end_exclusive(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("edge", _observed())])
    at_start = _json_rows(tmp_path, [{"timestamp": "2024-01-01T00:00:00Z"}], "start.json")
    report = score_run(run, at_start)
    assert report.anomalies[0].status == "detected"
    assert report.anomalies[0].hours_to_detect == 0.0

    at_end = _json_rows(tmp_path, [{"timestamp": "2024-01-02T00:00:00Z"}], "end.json")
    report = score_run(run, at_end)
    assert report.anomalies[0].status == "missed"
    assert report.false_positives == 1


def test_window_hours_override_via_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = _write_run(tmp_path, [_anomaly("wide", _observed())])
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T02:00:00Z"}])
    assert cli.main(["score", str(run), str(findings), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["detected"] == 1

    assert cli.main(["score", str(run), str(findings), "--window-hours", "1", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["window_hours"] == 1.0
    assert payload["totals"]["detected"] == 0
    assert payload["totals"]["missed"] == 1
    assert payload["totals"]["false_positives"] == 1


# ---------------------------------------------------------------------------
# Unattributed anomalies and manifest fallback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("service", ["ec2", "EC2", "AmazonEC2", "amazonec2"])
def test_unattributed_matches_expected_affected_service_and_product_code(
    tmp_path: Path, service: str
) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "expiry",
                _observed(
                    status="unattributed",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
                day=2,
                hour=0,
                sim_hour=48,
                expected_service="ec2",
            )
        ],
    )
    findings = _json_rows(
        tmp_path,
        [{"timestamp": "2024-01-03T01:00:00Z", "service": service}],
    )
    report = score_run(run, findings)
    assert report.anomalies[0].status == "detected"
    assert report.anomalies[0].hours_to_detect == pytest.approx(1.0)
    assert report.false_positives == 0


def test_unattributed_without_expected_service_accepts_any_service(
    tmp_path: Path,
) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "expiry",
                _observed(
                    status="unattributed",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
                sim_hour=24,
            )
        ],
    )
    with_service = _json_rows(
        tmp_path, [{"timestamp": "2024-01-02T01:00:00Z", "service": "ec2"}], "svc.json"
    )
    report = score_run(run, with_service)
    assert report.anomalies[0].status == "detected"
    assert report.false_positives == 0

    no_service = _json_rows(tmp_path, [{"timestamp": "2024-01-02T01:00:00Z"}], "plain.json")
    report = score_run(run, no_service)
    assert report.anomalies[0].status == "detected"


def test_unattributed_start_falls_back_to_day_and_hour_without_sim_hour(tmp_path: Path) -> None:
    entry = _anomaly(
        "fallback",
        _observed(
            status="unattributed",
            first_change_at=None,
            services=[],
            product_codes=[],
            account_ids=[],
            resource_ids=[],
        ),
        day=1,
        hour=2,
        expected_service="rds",
    )
    del entry["sim_hour"]
    run = _write_run(tmp_path, [entry])
    findings = _json_rows(
        tmp_path,
        [{"timestamp": "2024-01-02T03:00:00Z", "service": "rds"}],
    )
    report = score_run(run, findings)
    assert report.anomalies[0].status == "detected"
    assert report.anomalies[0].hours_to_detect == pytest.approx(1.0)


def test_manifest_not_required_when_first_change_at_present(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("fired", _observed())], manifest_start=None)
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T01:00:00Z"}])
    report = score_run(run, findings)
    assert report.detected == 1


def test_missing_manifest_for_fallback_is_clear_error(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "expiry",
                _observed(
                    status="unattributed",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
                sim_hour=24,
            )
        ],
        manifest_start=None,
    )
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-02T01:00:00Z"}])
    with pytest.raises(ScoreError, match="manifest.json"):
        score_run(run, findings)


# ---------------------------------------------------------------------------
# Ratios, totals and report structure
# ---------------------------------------------------------------------------


def test_null_ratios_with_no_eligible_anomalies(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [])
    findings = _json_rows(tmp_path, [])
    report = score_run(run, findings)
    assert report.detected == 0
    assert report.missed == 0
    assert report.not_fired == 0
    assert report.false_positives == 0
    assert report.recall is None
    assert report.precision is None
    assert report.f1 is None
    assert report.mean_hours_to_detect is None

    wrong = _write_findings(tmp_path, "late.json", [{"timestamp": "2024-01-01T00:00:00Z"}])
    report = score_run(run, wrong)
    assert report.recall is None
    assert report.precision == 0.0
    assert report.f1 is None
    assert report.mean_hours_to_detect is None


def test_null_precision_and_mean_when_no_findings(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly("a", _observed()),
            _anomaly("b", _observed(first_change_at="2024-01-01T06:00:00Z")),
        ],
    )
    findings = _json_rows(tmp_path, [])
    report = score_run(run, findings)
    assert report.detected == 0
    assert report.missed == 2
    assert report.recall == 0.0
    assert report.precision is None
    assert report.f1 is None
    assert report.mean_hours_to_detect is None


def test_all_not_fired_has_null_ratios(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "never",
                _observed(
                    status="not_fired",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
            )
        ],
        manifest_start=None,
    )
    report = score_run(run, _json_rows(tmp_path, []))
    assert report.not_fired == 1
    assert report.recall is None
    assert report.precision is None
    assert report.f1 is None
    assert report.mean_hours_to_detect is None


def test_ratio_math_and_report_structure(tmp_path: Path) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly("a", _observed(first_change_at="2024-01-01T00:00:00Z")),
            _anomaly("b", _observed(first_change_at="2024-01-01T10:00:00Z")),
        ],
    )
    findings = _json_rows(
        tmp_path,
        [
            {"timestamp": "2024-01-01T02:00:00Z"},
            {"timestamp": "2024-01-01T03:00:00Z"},  # duplicate
            {"timestamp": "2024-01-05T00:00:00Z"},  # false positive
        ],
    )
    report = score_run(run, findings)
    assert report.detected == 1
    assert report.missed == 1
    assert report.duplicates == 1
    assert report.false_positives == 1
    assert report.recall == pytest.approx(0.5)
    assert report.precision == pytest.approx(0.5)
    assert report.f1 == pytest.approx(0.5)
    assert report.mean_hours_to_detect == pytest.approx(2.0)

    payload = report.to_dict()
    assert list(payload) == ["window_hours", "anomalies", "totals"]
    assert list(payload["totals"]) == [
        "detected",
        "missed",
        "not_fired",
        "false_positives",
        "duplicates",
        "recall",
        "precision",
        "f1",
        "mean_hours_to_detect",
    ]
    assert payload["anomalies"][0] == {
        "name": "a",
        "status": "detected",
        "hours_to_detect": 2.0,
    }
    assert payload["anomalies"][1] == {
        "name": "b",
        "status": "missed",
        "hours_to_detect": None,
    }
    text = report.format_text()
    assert "a" in text and "b" in text
    assert "recall" in text and "precision" in text


# ---------------------------------------------------------------------------
# CLI exit codes, thresholds and output
# ---------------------------------------------------------------------------


def test_cli_success_and_stable_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = _write_run(tmp_path, [_anomaly("a", _observed())])
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T01:00:00Z"}])
    args = ["score", str(run), str(findings), "--json"]
    assert cli.main(args) == 0
    first = capsys.readouterr()
    assert first.err == ""
    payload = json.loads(first.out)
    assert payload["window_hours"] == 24.0
    assert payload["totals"]["detected"] == 1
    assert payload["totals"]["recall"] == 1.0
    assert payload["totals"]["precision"] == 1.0
    assert payload["totals"]["f1"] == 1.0
    assert payload["totals"]["mean_hours_to_detect"] == 1.0
    assert list(payload) == ["window_hours", "anomalies", "totals"]
    assert list(payload["anomalies"][0]) == ["name", "status", "hours_to_detect"]

    assert cli.main(args) == 0
    second = capsys.readouterr()
    assert first.out == second.out


def test_cli_thresholds_return_exit_code_4(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly("a", _observed(first_change_at="2024-01-01T00:00:00Z")),
            _anomaly("b", _observed(first_change_at="2024-01-01T10:00:00Z")),
        ],
    )
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T01:00:00Z"}])

    # recall 0.5, precision 1.0
    assert cli.main(["score", str(run), str(findings), "--min-recall", "0.8"]) == 4
    captured = capsys.readouterr()
    assert "recall" in captured.err
    assert captured.out  # report still printed

    assert cli.main(["score", str(run), str(findings), "--min-recall", "0.5"]) == 0
    capsys.readouterr()

    assert cli.main(["score", str(run), str(findings), "--min-precision", "1.0"]) == 0
    capsys.readouterr()

    noisy = _json_rows(
        tmp_path,
        [
            {"timestamp": "2024-01-01T01:00:00Z"},
            {"timestamp": "2024-01-05T00:00:00Z"},
        ],
        "noisy.json",
    )
    assert cli.main(["score", str(run), str(noisy), "--min-precision", "0.9"]) == 4
    captured = capsys.readouterr()
    assert "precision" in captured.err
    assert captured.out


def test_cli_threshold_null_ratio_returns_4(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _write_run(
        tmp_path,
        [
            _anomaly(
                "never",
                _observed(
                    status="not_fired",
                    first_change_at=None,
                    services=[],
                    product_codes=[],
                    account_ids=[],
                    resource_ids=[],
                ),
            )
        ],
        manifest_start=None,
    )
    findings = _json_rows(tmp_path, [])
    assert cli.main(["score", str(run), str(findings), "--min-recall", "0"]) == 4
    captured = capsys.readouterr()
    assert "recall" in captured.err and captured.out
    assert (
        cli.main(["score", str(run), str(findings), "--min-precision", "0"]) == EXIT_SCORE_THRESHOLD
    )
    captured = capsys.readouterr()
    assert "precision" in captured.err and captured.out


def test_cli_input_errors_return_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    valid_run = _write_run(tmp_path, [_anomaly("a", _observed())])
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T01:00:00Z"}])

    assert cli.main(["score", str(tmp_path / "missing_run"), str(findings)]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("Error:")
    assert "Run directory not found" in captured.err

    no_anomalies = tmp_path / "no_anomalies"
    no_anomalies.mkdir()
    assert cli.main(["score", str(no_anomalies), str(findings)]) == 1
    assert "anomalies.json" in capsys.readouterr().err

    old_run = tmp_path / "old_run"
    (old_run / "ground_truth").mkdir(parents=True)
    (old_run / "ground_truth" / "anomalies.json").write_text(
        json.dumps([{"name": "old", "day": 0, "hour": 0}]),
        encoding="utf-8",
    )
    assert cli.main(["score", str(old_run), str(findings)]) == 1
    err = capsys.readouterr().err
    assert "older CURGen version" in err
    assert "observed" in err

    malformed_run = tmp_path / "malformed_run"
    (malformed_run / "ground_truth").mkdir(parents=True)
    (malformed_run / "ground_truth" / "anomalies.json").write_text("{not json", encoding="utf-8")
    assert cli.main(["score", str(malformed_run), str(findings)]) == 1
    assert "malformed_run" in capsys.readouterr().err

    malformed_json = _json_rows(
        tmp_path, [{"timestamp": "2024-01-01T00:00:00Z"}, {"timestamp": "oops"}], "bad.json"
    )
    assert cli.main(["score", str(valid_run), str(malformed_json)]) == 1
    err = capsys.readouterr().err
    assert "row 2" in err
    assert "oops" in err

    malformed_csv = tmp_path / "bad.csv"
    malformed_csv.write_text("timestamp\n2024-01-01T00:00:00Z\nnope\n", encoding="utf-8")
    assert cli.main(["score", str(valid_run), str(malformed_csv)]) == 1
    err = capsys.readouterr().err
    assert "row 3" in err
    assert "nope" in err

    assert cli.main(["score", str(valid_run), str(tmp_path / "missing.json")]) == 1
    assert "Findings file not found" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["--min-recall", "-0.1"],
        ["--min-recall", "1.1"],
        ["--min-precision", "-0.01"],
        ["--min-precision", "1.01"],
        ["--window-hours", "0"],
        ["--window-hours", "-2"],
    ],
)
def test_cli_out_of_range_arguments_exit_2(tmp_path: Path, args: list[str]) -> None:
    run = _write_run(tmp_path, [_anomaly("a", _observed())])
    findings = _json_rows(tmp_path, [{"timestamp": "2024-01-01T01:00:00Z"}])
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["score", str(run), str(findings), *args])
    assert exc_info.value.code == 2


# ---------------------------------------------------------------------------
# End-to-end on the saas_startup archetype
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def saas_startup_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[dict[str, Any]]]:
    """Run saas_startup once (ground truth only, including manifest)."""
    output_dir = tmp_path_factory.mktemp("score_saas_startup")
    scenario = load_scenario(str(SAAS_STARTUP))
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=str(SAAS_STARTUP),
    )
    observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        commitment_ledger=director.commitment_ledger,
        payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
    )
    if scenario.anomalies:
        observer.set_anomaly_definitions(scenario.anomalies)
    director.add_observer(observer)
    director.run()
    anomalies = json.loads(
        (output_dir / "ground_truth" / "anomalies.json").read_text(encoding="utf-8")
    )
    return output_dir, anomalies


def _perfect_saas_findings(anomalies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entry in anomalies:
        observed = entry["observed"]
        if observed["status"] not in {"fired", "unattributed"}:
            continue
        # What a CUR reader sees: the row's hour, not the second the change happened.
        row: dict[str, Any] = {"timestamp": f"{observed['first_change_at'][:13]}:00:00Z"}
        if observed["services"]:
            row["service"] = observed["services"][0]
        if observed["account_ids"]:
            row["account_id"] = observed["account_ids"][0]
        if observed["resource_ids"]:
            row["resource_id"] = observed["resource_ids"][0]
        rows.append(row)
    return rows


def test_score_saas_startup_end_to_end(
    saas_startup_run: tuple[Path, list[dict[str, Any]]],
    tmp_path: Path,
) -> None:
    run_dir, anomalies = saas_startup_run
    fired = [entry for entry in anomalies if entry["observed"]["status"] == "fired"]
    assert {entry["name"] for entry in fired} == {
        "wrong_instance_type",
        "forgotten_test_rds",
    }
    perfect_rows = _perfect_saas_findings(anomalies)
    assert len(perfect_rows) == 2

    perfect = _json_rows(tmp_path, perfect_rows, "perfect.json")
    report = score_run(run_dir, perfect)
    assert report.detected == 2
    assert report.missed == 0
    assert report.not_fired == 0
    assert report.false_positives == 0
    assert report.duplicates == 0
    assert report.recall == pytest.approx(1.0)
    assert report.precision == pytest.approx(1.0)
    assert report.f1 == pytest.approx(1.0)
    assert report.mean_hours_to_detect == pytest.approx(0.0)
    assert [item.status for item in report.anomalies] == ["detected", "detected"]
    assert [item.hours_to_detect for item in report.anomalies] == [0.0, 0.0]

    partial = _json_rows(tmp_path, perfect_rows[:1], "partial.json")
    report = score_run(run_dir, partial)
    assert report.detected == 1
    assert report.missed == 1
    assert report.false_positives == 0
    assert report.recall == pytest.approx(0.5)
    assert report.precision == pytest.approx(1.0)
    assert report.f1 == pytest.approx(2 * 0.5 * 1.0 / 1.5)
    by_name = {item.name: item for item in report.anomalies}
    detected_name = fired[0]["name"]
    missed_name = fired[1]["name"]
    assert by_name[detected_name].status == "detected"
    assert by_name[detected_name].hours_to_detect == pytest.approx(0.0)
    assert by_name[missed_name].status == "missed"
    assert by_name[missed_name].hours_to_detect is None

    noisy_rows = [*perfect_rows, {"timestamp": "2024-03-01T00:00:00Z"}]
    noisy = _json_rows(tmp_path, noisy_rows, "noisy.json")
    report = score_run(run_dir, noisy)
    assert report.detected == 2
    assert report.missed == 0
    assert report.false_positives == 1
    assert report.duplicates == 0
    assert report.recall == pytest.approx(1.0)
    assert report.precision == pytest.approx(2 / 3)
    assert report.f1 == pytest.approx(0.8)
    assert [item.status for item in report.anomalies] == ["detected", "detected"]
    assert [item.hours_to_detect for item in report.anomalies] == [0.0, 0.0]


# ---------------------------------------------------------------------------
# Matching against what a CUR reader actually sees
# ---------------------------------------------------------------------------


def test_finding_stamped_with_the_cur_hour_matches_a_mid_hour_change(tmp_path: Path) -> None:
    """CUR rows start on the hour, a little before a change made within that hour."""
    run = _write_run(tmp_path, [_anomaly("a", _observed(first_change_at="2024-01-01T14:00:45Z"))])
    findings = _json_rows(
        tmp_path, [{"timestamp": "2024-01-01T14:00:00Z"}, {"timestamp": "2024-01-01T13:00:00Z"}]
    )
    report = score_run(run, findings)
    assert (report.detected, report.false_positives) == (1, 1)
    assert report.anomalies[0].hours_to_detect == 0.0


def test_time_to_detect_uses_the_earliest_finding_whatever_the_file_order(tmp_path: Path) -> None:
    run = _write_run(tmp_path, [_anomaly("a", _observed())])
    rows = [{"timestamp": f"2024-01-01T{hour:02d}:00:00Z"} for hour in (9, 2, 5)]
    for ordering in (rows, rows[::-1]):
        report = score_run(run, _json_rows(tmp_path, ordering))
        assert report.anomalies[0].hours_to_detect == 2.0
        assert report.duplicates == 2


def test_unattributed_anomaly_does_not_reject_details_it_never_recorded(tmp_path: Path) -> None:
    observed = _observed(
        status="unattributed",
        first_change_at=None,
        services=[],
        product_codes=[],
        account_ids=[],
        resource_ids=[],
    )
    run = _write_run(tmp_path, [_anomaly("expiry", observed, expected_service="ec2")])
    row = {"timestamp": "2024-01-01T01:00:00Z", "account_id": "1", "resource_id": "i-1"}
    assert score_run(run, _json_rows(tmp_path, [{**row, "service": "AmazonEC2"}])).detected == 1
    assert score_run(run, _json_rows(tmp_path, [{**row, "service": "s3"}])).detected == 0
