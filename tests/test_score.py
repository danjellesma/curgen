"""``curgen score`` grades a findings file against a run's recorded anomalies."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from curgen import cli
from curgen.score import EXIT_SCORE_THRESHOLD, Finding, ScoreError, load_findings, score_run

ROOT = Path(__file__).resolve().parent.parent
SAAS_STARTUP = ROOT / "scenarios" / "archetypes" / "saas_startup.yaml"
START = "2024-01-01T00:00:00Z"

#: What an anomaly that changed one EC2 instance records.
_FIRED: dict[str, Any] = {
    "status": "fired",
    "first_change_at": START,
    "services": ["ec2"],
    "product_codes": ["AmazonEC2"],
    "account_ids": ["111122223333"],
    "resource_ids": ["i-0001", "i-0002"],
}
_NOTHING_RECORDED: dict[str, Any] = {
    "first_change_at": None,
    "services": [],
    "product_codes": [],
    "account_ids": [],
    "resource_ids": [],
}


def _anomaly(name: str = "a", *, entry: dict[str, Any] | None = None, **observed: Any) -> Any:
    """An ``anomalies.json`` entry; ``observed`` overrides what the run recorded."""
    return {
        "name": name,
        "day": 0,
        "hour": 0,
        "sim_hour": 0,
        **(entry or {}),
        "observed": _FIRED | observed,
    }


def _unattributed(**entry: Any) -> Any:
    """A bill change with no resource to blame, such as an expiring commitment."""
    return _anomaly(entry=entry, status="unattributed", **_NOTHING_RECORDED)


def _not_fired() -> Any:
    return _anomaly("never", status="not_fired", **_NOTHING_RECORDED)


def _write_run(tmp_path: Path, anomalies: Any, manifest: Any = None) -> Path:
    """Write the two files scoring reads; strings are written as they are."""

    def text(content: Any) -> str:
        return content if isinstance(content, str) else json.dumps(content)

    run_dir = tmp_path / "run"
    (run_dir / "ground_truth").mkdir(parents=True, exist_ok=True)
    (run_dir / "ground_truth" / "anomalies.json").write_text(text(anomalies))
    if manifest is not None:
        (run_dir / "manifest.json").write_text(text(manifest))
    return run_dir


def _write_findings(tmp_path: Path, rows: Any) -> Path:
    path = tmp_path / "findings.json"
    path.write_text(rows if isinstance(rows, str) else json.dumps(rows))
    return path


def _score(tmp_path: Path, anomalies: Any, rows: Any, **kwargs: Any) -> Any:
    run = _write_run(tmp_path, anomalies, {"start_time": "2024-01-01T00:00:00"})
    return score_run(run, _write_findings(tmp_path, rows), **kwargs)


def _at(time: str, **fields: str) -> dict[str, str]:
    return {"timestamp": f"2024-01-{time}", **fields}


class TestLoadFindings:
    def test_json_and_csv_give_the_same_findings(self, tmp_path: Path) -> None:
        """Spreadsheet CSVs bring a BOM, padded headers and blank rows; offsets become UTC."""
        json_path = tmp_path / "findings.JSON"
        json_path.write_text(
            json.dumps(
                [
                    {
                        "timestamp": "2024-01-01T02:00:00+02:00",
                        "service": " ec2 ",
                        "account_id": "111122223333",
                        "resource_id": "i-0001",
                        "extra": 7,
                    },
                    {"timestamp": "2024-01-02", "service": ""},
                    {"timestamp": "2024-01-03T04:00:00"},
                ]
            )
        )
        csv_path = tmp_path / "findings.CSV"
        csv_path.write_text(
            "\ufefftimestamp , service,account_id,resource_id,extra\n"
            "2024-01-01T02:00:00+02:00, ec2 ,111122223333,i-0001,7\n"
            ",,,,\n"
            "2024-01-02,,,,\n"
            "2024-01-03T04:00:00\n",
            encoding="utf-8",
        )
        expected = [
            Finding(
                timestamp=datetime(2024, 1, 1, 0, tzinfo=UTC),
                service="ec2",
                account_id="111122223333",
                resource_id="i-0001",
            ),
            Finding(timestamp=datetime(2024, 1, 2, tzinfo=UTC), date_only=True),
            Finding(timestamp=datetime(2024, 1, 3, 4, tzinfo=UTC)),
        ]
        assert load_findings(json_path) == expected
        assert load_findings(csv_path) == expected

    @pytest.mark.parametrize(
        ("name", "content", "message"),
        [
            ("f.txt", "timestamp\n", "Unsupported findings file extension"),
            ("f.json", "{", "Invalid JSON"),
            ("f.json", "{}", "must contain a JSON array"),
            ("f.json", '["2024-01-01"]', "row 1 .*must be an object"),
            ("f.json", '[{"service": "ec2"}]', "row 1 .*missing required field 'timestamp'"),
            ("f.json", '[{"timestamp": 5}]', "row 1 .*'timestamp' must be a string, got 5"),
            ("f.json", '[{"timestamp": " "}]', "row 1 .*'timestamp' has invalid value"),
            (
                "f.json",
                '[{"timestamp": "2024-01-01"}, {"timestamp": "2024-02-30"}]',
                "row 2 .*'timestamp' has invalid value '2024-02-30'",
            ),
            (
                "f.json",
                '[{"timestamp": "2024-01-01", "service": 4}]',
                "row 1 .*'service' must be a string, got 4",
            ),
            ("f.csv", "", "no header row"),
            ("f.csv", "time,service\n", "missing required column 'timestamp'"),
            ("f.csv", "timestamp\n2024-01-01\nnope\n", "row 3 .*'timestamp' .*'nope'"),
            ("f.csv", "timestamp\n2024-01-01,ec2\n", "row 2 .*too many fields"),
        ],
    )
    def test_malformed_file_says_what_and_where(
        self, tmp_path: Path, name: str, content: str, message: str
    ) -> None:
        path = tmp_path / name
        path.write_text(content)
        with pytest.raises(ScoreError, match=message):
            load_findings(path)

    def test_missing_file_directory_and_binary_file(self, tmp_path: Path) -> None:
        with pytest.raises(ScoreError, match="not found"):
            load_findings(tmp_path / "missing.json")
        (tmp_path / "dir.json").mkdir()
        with pytest.raises(ScoreError, match="not a file"):
            load_findings(tmp_path / "dir.json")
        for name in ("binary.json", "binary.csv"):
            (tmp_path / name).write_bytes(b"\xff\xfe\x00")
            with pytest.raises(ScoreError, match="Cannot read findings file"):
                load_findings(tmp_path / name)


class TestMatching:
    @pytest.mark.parametrize(
        ("fields", "detected"),
        [
            ({}, True),
            ({"service": "nat_gateway"}, True),
            ({"service": "NAT-GATEWAY"}, True),
            ({"service": "AmazonEC2"}, True),
            ({"service": "rds"}, False),
            ({"account_id": "111122223333", "resource_id": "i-0002"}, True),
            ({"account_id": "999999999999"}, False),
            ({"resource_id": "i-other"}, False),
            ({"service": "nat_gateway", "resource_id": "i-other"}, False),
        ],
    )
    def test_every_supplied_field_must_agree(
        self, tmp_path: Path, fields: dict[str, str], detected: bool
    ) -> None:
        report = _score(
            tmp_path, [_anomaly(services=["nat_gateway"])], [_at("01T03:00:00Z", **fields)]
        )
        assert (report.detected, report.false_positives) == ((1, 0) if detected else (0, 1))

    @pytest.mark.parametrize(
        ("expected_service", "service", "detected"),
        [
            ("ec2", "EC2", True),
            ("ec2", "AmazonEC2", True),
            ("AmazonEC2", "ec2", True),
            ("ec2", "s3", False),
            (None, "s3", True),
        ],
    )
    def test_unattributed_anomaly_only_checks_the_expected_service(
        self, tmp_path: Path, expected_service: str | None, service: str, detected: bool
    ) -> None:
        """It recorded no account or resource, so a finding that names one still matches."""
        entry = {"expected_detection": {"affected_service": expected_service}}
        finding = _at("01T01:00:00Z", service=service, account_id="1", resource_id="i-1")
        assert _score(tmp_path, [_unattributed(**entry)], [finding]).detected == int(detected)

    @pytest.mark.parametrize(
        "entry", [{"sim_hour": 26}, {"sim_hour": None, "day": 1, "hour": 2}], ids=["sim", "day"]
    )
    def test_unattributed_anomaly_starts_when_it_was_scheduled(
        self, tmp_path: Path, entry: dict[str, Any]
    ) -> None:
        report = _score(tmp_path, [_unattributed(**entry)], [_at("02T03:00:00Z")])
        assert report.anomalies[0].hours_to_detect == 1.0

    def test_overlapping_anomalies_credit_the_most_recent_start(self, tmp_path: Path) -> None:
        anomalies = [_anomaly("earlier"), _anomaly("later", first_change_at="2024-01-01T06:00:00Z")]
        report = _score(tmp_path, anomalies, [_at("01T07:00:00Z")])
        assert [(a.name, a.status, a.hours_to_detect) for a in report.anomalies] == [
            ("earlier", "missed", None),
            ("later", "detected", 1.0),
        ]

    @pytest.mark.parametrize(
        ("time", "hours"),
        [
            ("06T11:59:59Z", None),
            # CUR rows are stamped on the hour, before a change made within that hour.
            ("06T12:00:00Z", 0.0),
            ("07T11:59:59Z", pytest.approx(24, abs=0.001)),
            ("07T12:00:00Z", None),
            # A bare date stands for its whole UTC day, and matches if any of it overlaps.
            ("05", None),
            ("06", 0.0),
            ("07", 12.0),
            ("08", None),
        ],
    )
    def test_window_edges(self, tmp_path: Path, time: str, hours: Any) -> None:
        """The window is ``[12:00, 12:00 next day)`` for a change at 12:00:45."""
        anomaly = _anomaly(first_change_at="2024-01-06T12:00:45Z")
        report = _score(tmp_path, [anomaly], [_at(time)])
        assert report.anomalies[0].hours_to_detect == hours
        assert report.false_positives == (1 if hours is None else 0)

    def test_window_hours_sets_the_length(self, tmp_path: Path) -> None:
        findings = [_at("01T02:00:00Z")]
        assert _score(tmp_path, [_anomaly()], findings, window_hours=2.5).detected == 1
        assert _score(tmp_path, [_anomaly()], findings, window_hours=2).detected == 0
        for bad in (0, -1, float("nan"), float("inf")):
            with pytest.raises(ScoreError, match="window_hours must be greater than 0"):
                _score(tmp_path, [_anomaly()], findings, window_hours=bad)


class TestReport:
    def test_counts_ratios_and_structure(self, tmp_path: Path) -> None:
        """2 of 3 detected, 1 false positive, and extra hits counted apart from precision.

        The earliest finding sets the detection time, although it is not first in the file.
        """
        report = _score(
            tmp_path,
            [
                _anomaly("first"),
                _anomaly("second", first_change_at="2024-01-05T00:00:00Z"),
                _anomaly("third", first_change_at="2024-01-10T00:00:00Z"),
                _not_fired(),
            ],
            [
                _at("01T09:00:00Z"),
                _at("01T02:00:00Z"),
                _at("05T05:00:00Z"),
                _at("20T00:00:00Z"),
            ],
        )
        assert report.to_dict() == {
            "window_hours": 24.0,
            "anomalies": [
                {"name": "first", "status": "detected", "hours_to_detect": 2.0},
                {"name": "second", "status": "detected", "hours_to_detect": 5.0},
                {"name": "third", "status": "missed", "hours_to_detect": None},
                {"name": "never", "status": "not_fired", "hours_to_detect": None},
            ],
            "totals": {
                "detected": 2,
                "missed": 1,
                "not_fired": 1,
                "false_positives": 1,
                "duplicates": 1,
                "recall": pytest.approx(2 / 3),
                "precision": pytest.approx(2 / 3),
                "f1": pytest.approx(2 / 3),
                "mean_hours_to_detect": 3.5,
            },
        }
        lines = [line.split() for line in report.format_text().splitlines()]
        assert ["detected", "first", "2.0", "h"] in lines
        assert ["missed", "third", "n/a"] in lines
        assert ["recall:", "0.67"] in lines
        assert ["mean_hours_to_detect:", "3.5", "h"] in lines

    @pytest.mark.parametrize(
        ("anomalies", "rows", "recall", "precision"),
        [
            ([], [], None, None),
            ([], [_at("01")], None, 0.0),
            ([_not_fired()], [_at("01")], None, 0.0),
            ([_anomaly()], [], 0.0, None),
            ([_anomaly()], [_at("20")], 0.0, 0.0),
        ],
    )
    def test_undefined_ratios_are_null_not_zero(
        self,
        tmp_path: Path,
        anomalies: Any,
        rows: Any,
        recall: float | None,
        precision: float | None,
    ) -> None:
        report = _score(tmp_path, anomalies, rows)
        assert (report.recall, report.precision) == (recall, precision)
        assert report.f1 is None
        assert report.mean_hours_to_detect is None
        assert ("(none)" in report.format_text()) == (not anomalies)


class TestBrokenRun:
    @pytest.mark.parametrize(
        ("anomalies", "message"),
        [
            ("{", "Invalid JSON in anomalies file"),
            ({}, "must contain a JSON array"),
            (["a"], "entry 1 .*must be an object"),
            ([{"observed": {}}], "entry 1 .*invalid 'name'"),
            ([{"name": "old", "day": 0}], "'old' .*no 'observed' block.*older CURGen version"),
            ([_anomaly(status="maybe")], "'status' has invalid value 'maybe'"),
            ([_anomaly(first_change_at=5)], "'first_change_at' must be a timestamp"),
            ([_anomaly(first_change_at="soon")], "'first_change_at' .*invalid value 'soon'"),
            ([_anomaly(services="ec2")], "'services' must be a list of strings"),
            ([_anomaly(account_ids=[1])], "'account_ids' must be a list of strings"),
            ([_unattributed(sim_hour="9")], "'sim_hour' must be a number, got '9'"),
            ([_unattributed(sim_hour=None, day="x")], r"cannot resolve sim_hour \(day='x'"),
        ],
    )
    def test_malformed_anomalies(self, tmp_path: Path, anomalies: Any, message: str) -> None:
        with pytest.raises(ScoreError, match=message):
            _score(tmp_path, anomalies, [])

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [
            (None, r"manifest\.json was not found"),
            ("{", "Invalid JSON in manifest"),
            ([], "must contain a JSON object"),
            ({"start_time": " "}, "no usable field 'start_time'"),
        ],
    )
    def test_manifest_is_needed_only_for_a_scheduled_start(
        self, tmp_path: Path, manifest: Any, message: str
    ) -> None:
        findings = _write_findings(tmp_path, [_at("01T01:00:00Z")])
        assert score_run(_write_run(tmp_path, [_anomaly()], manifest), findings).detected == 1
        with pytest.raises(ScoreError, match=message):
            score_run(_write_run(tmp_path, [_unattributed()], manifest), findings)

    def test_run_path_problems(self, tmp_path: Path) -> None:
        findings = _write_findings(tmp_path, [])
        with pytest.raises(ScoreError, match="Run directory not found"):
            score_run(tmp_path / "missing", findings)
        with pytest.raises(ScoreError, match="not a directory"):
            score_run(findings, findings)
        with pytest.raises(ScoreError, match=r"not found: .*anomalies\.json"):
            score_run(tmp_path, findings)


class TestCommand:
    def test_json_report_and_input_error(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        run = _write_run(tmp_path, [_anomaly()])
        findings = _write_findings(tmp_path, [_at("01T02:00:00Z")])
        args = ["score", str(run), str(findings), "--window-hours", "3", "--json"]
        assert cli.main(args) == 0
        assert json.loads(capsys.readouterr().out) == score_run(run, findings, 3).to_dict()

        assert cli.main(["score", str(tmp_path / "missing"), str(findings)]) == 1
        captured = capsys.readouterr()
        assert captured.err.startswith("Error: Run directory not found")
        assert captured.out == ""

    @pytest.mark.parametrize(
        ("args", "below"),
        [
            (["--min-recall", "0.5", "--min-precision", "0.5"], []),
            (["--min-recall", "0.51"], ["recall"]),
            (["--min-precision", "0.51"], ["precision"]),
            (["--min-recall", "1", "--min-precision", "1"], ["recall", "precision"]),
        ],
    )
    def test_thresholds(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        args: list[str],
        below: list[str],
    ) -> None:
        """Recall and precision are both 0.5; the report prints whether or not that passes."""
        run = _write_run(
            tmp_path, [_anomaly("a"), _anomaly("b", first_change_at="2024-01-10T00:00:00Z")]
        )
        findings = _write_findings(tmp_path, [_at("01T01:00:00Z"), _at("20T00:00:00Z")])
        assert cli.main(["score", str(run), str(findings), *args]) == (
            EXIT_SCORE_THRESHOLD if below else 0
        )
        captured = capsys.readouterr()
        assert "Score report" in captured.out
        assert [name for name in ("recall", "precision") if name in captured.err] == below

    @pytest.mark.parametrize("option", ["--min-recall", "--min-precision"])
    def test_undefined_ratio_fails_any_threshold(self, tmp_path: Path, option: str) -> None:
        """A run with nothing to detect must not pass a quality gate by default."""
        run = _write_run(tmp_path, [])
        findings = _write_findings(tmp_path, [])
        assert cli.main(["score", str(run), str(findings), option, "0"]) == EXIT_SCORE_THRESHOLD

    @pytest.mark.parametrize(
        "args",
        [
            ["--min-recall", "-0.1"],
            ["--min-recall", "1.1"],
            ["--min-precision", "-0.01"],
            ["--min-precision", "1.01"],
            ["--window-hours", "0"],
            ["--window-hours", "-2"],
            ["--window-hours", "nan"],
        ],
    )
    def test_out_of_range_arguments_exit_2(self, args: list[str]) -> None:
        with pytest.raises(SystemExit) as exc_info:
            cli.main(["score", "run", "findings.json", *args])
        assert exc_info.value.code == 2


def test_real_run_scores_perfectly_against_its_own_ground_truth(tmp_path: Path) -> None:
    """Scoring reads the files a run really writes, with timestamps as a CUR reader sees them."""
    code = cli.run_simulation(str(SAAS_STARTUP), str(tmp_path / "out"), progress=False, quiet=True)
    assert code == 0
    (run_dir,) = (tmp_path / "out").iterdir()
    anomalies = json.loads((run_dir / "ground_truth" / "anomalies.json").read_text())
    rows = [
        {
            "timestamp": f"{entry['observed']['first_change_at'][:13]}:00:00Z",
            "service": entry["observed"]["services"][0],
            "account_id": entry["observed"]["account_ids"][0],
            "resource_id": entry["observed"]["resource_ids"][0],
        }
        for entry in anomalies
    ]
    before_any_anomaly = {"timestamp": "2024-03-01T00:00:00Z"}
    report = score_run(run_dir, _write_findings(tmp_path, [*rows, before_any_anomaly]))
    assert [(a.name, a.status, a.hours_to_detect) for a in report.anomalies] == [
        ("wrong_instance_type", "detected", 0.0),
        ("forgotten_test_rds", "detected", 0.0),
    ]
    assert (report.recall, report.false_positives, report.duplicates) == (1.0, 1, 0)
