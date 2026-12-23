"""Score detector findings against a CURGen run's ground truth.

A findings file lists when a detector flagged an anomaly, in either CSV or JSON.
Each finding may name a service, account and/or resource. Scoring matches findings
against the eligible anomalies in ``ground_truth/anomalies.json``: anomalies that
actually fired, or that changed the bill without a resource-level attribution.
Findings outside every eligible anomaly's window are false positives; extra
findings inside an already detected anomaly's window are duplicates.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from curgen.service_names import SERVICE_PRODUCT_CODES

#: Exit code for a completed score whose recall or precision falls below a
#: requested threshold (output is still printed, so it can be inspected).
EXIT_SCORE_THRESHOLD = 4

#: The outcome recorded for one anomaly in the report.
AnomalyStatus = Literal["detected", "missed", "not_fired"]

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DAY = timedelta(hours=24)


class ScoreError(Exception):
    """A user-facing error in the run output or findings file."""


@dataclass(frozen=True)
class Finding:
    """One detector finding loaded from a CSV or JSON file.

    Attributes:
        timestamp: UTC instant of the finding, or UTC midnight of the flagged
            day when ``date_only`` is true.
        date_only: Whether the source value was a bare ``YYYY-MM-DD`` date that
            represents the whole UTC day.
        service: Optional service name or CUR product code.
        account_id: Optional AWS account ID.
        resource_id: Optional AWS resource ID.
    """

    timestamp: datetime
    date_only: bool = False
    service: str | None = None
    account_id: str | None = None
    resource_id: str | None = None


@dataclass(frozen=True)
class AnomalyScore:
    """The scoring outcome for one declared anomaly.

    Attributes:
        name: The anomaly's name from ``ground_truth/anomalies.json``.
        status: ``detected``, ``missed`` or ``not_fired``.
        hours_to_detect: Hours from the start of the anomaly's first hour to the earliest
            matching finding, or ``None``
            when the anomaly was not detected or never fired.
    """

    name: str
    status: AnomalyStatus
    hours_to_detect: float | None = None


@dataclass(frozen=True)
class ScoreReport:
    """Per-anomaly outcomes and aggregate detector metrics.

    Attributes:
        window_hours: Length of the detection window after each anomaly start.
        anomalies: One outcome per declared anomaly, in ground-truth order.
        detected: Number of eligible anomalies detected.
        missed: Number of eligible anomalies not detected.
        not_fired: Number of anomalies that never changed the bill.
        false_positives: Findings that matched no eligible anomaly.
        duplicates: Extra findings matching an already detected anomaly.
        recall: ``detected / (detected + missed)``, or ``None`` when there are
            no eligible anomalies.
        precision: ``detected / (detected + false_positives)``, or ``None`` when
            there are no findings matched to or rejected against eligible anomalies.
        f1: Harmonic mean of recall and precision, or ``None`` when either is
            ``None`` or both are zero.
        mean_hours_to_detect: Mean detection time over detected anomalies, or
            ``None`` when none were detected.
    """

    window_hours: float
    anomalies: tuple[AnomalyScore, ...]
    detected: int
    missed: int
    not_fired: int
    false_positives: int
    duplicates: int
    recall: float | None
    precision: float | None
    f1: float | None
    mean_hours_to_detect: float | None

    def to_dict(self) -> dict[str, Any]:
        """Return the stable, JSON-ready report structure."""
        return {
            "window_hours": float(self.window_hours),
            "anomalies": [
                {
                    "name": anomaly.name,
                    "status": anomaly.status,
                    "hours_to_detect": _rounded_hours(anomaly.hours_to_detect),
                }
                for anomaly in self.anomalies
            ],
            "totals": {
                "detected": self.detected,
                "missed": self.missed,
                "not_fired": self.not_fired,
                "false_positives": self.false_positives,
                "duplicates": self.duplicates,
                "recall": self.recall,
                "precision": self.precision,
                "f1": self.f1,
                "mean_hours_to_detect": _rounded_hours(self.mean_hours_to_detect),
            },
        }

    def format_text(self) -> str:
        """Return a concise human-readable report."""
        lines = [f"Score report (window {self.window_hours:g}h)", "Anomalies:"]
        if self.anomalies:
            status_width = max(len(anomaly.status) for anomaly in self.anomalies)
            name_width = max(len(anomaly.name) for anomaly in self.anomalies)
            for anomaly in self.anomalies:
                hours = (
                    "n/a" if anomaly.hours_to_detect is None else f"{anomaly.hours_to_detect:.1f} h"
                )
                lines.append(
                    f"  {anomaly.status:<{status_width}}  {anomaly.name:<{name_width}}  {hours}"
                )
        else:
            lines.append("  (none)")
        lines.append("Totals:")
        lines.append(f"  detected: {self.detected}")
        lines.append(f"  missed: {self.missed}")
        lines.append(f"  not_fired: {self.not_fired}")
        lines.append(f"  false_positives: {self.false_positives}")
        lines.append(f"  duplicates: {self.duplicates}")
        lines.append(f"  recall: {_format_ratio(self.recall)}")
        lines.append(f"  precision: {_format_ratio(self.precision)}")
        lines.append(f"  f1: {_format_ratio(self.f1)}")
        mean_hours = (
            "n/a" if self.mean_hours_to_detect is None else f"{self.mean_hours_to_detect:.1f} h"
        )
        lines.append(f"  mean_hours_to_detect: {mean_hours}")
        return "\n".join(lines)


@dataclass(frozen=True)
class _EligibleAnomaly:
    """An anomaly that can be detected, with its resolved start and match sets.

    A match set is ``None`` when the run recorded nothing to compare against, as for an
    unattributed anomaly's resources, so a finding that fills that field still matches.
    """

    index: int
    name: str
    start: datetime
    service_tokens: frozenset[str] | None
    account_ids: frozenset[str] | None
    resource_ids: frozenset[str] | None


def _rounded_hours(value: float | None) -> float | None:
    """Round an hours value for display, preserving ``None`` and avoiding -0.0."""
    if value is None:
        return None
    rounded = round(value, 6)
    return 0.0 if rounded == 0 else rounded


def _format_ratio(value: float | None) -> str:
    """Format a ratio for the text report."""
    return "n/a" if value is None else f"{value:.2f}"


def _normalize_service(value: str) -> str:
    """Normalize a service name or product code for case-insensitive matching."""
    return value.strip().lower().replace("_", "").replace("-", "")


def _parse_iso_timestamp(raw: str, context: str) -> datetime:
    """Parse an ISO 8601 timestamp as UTC; a bare date means UTC midnight."""
    text = raw.strip()
    if _DATE_ONLY_RE.match(text):
        try:
            day = date.fromisoformat(text)
        except ValueError as e:
            raise ScoreError(f"{context} has invalid value {raw!r}: {e}") from None
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as e:
        raise ScoreError(f"{context} has invalid value {raw!r}: {e}") from None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _optional_text(row: Mapping[str, object], field: str, row_label: str, path: Path) -> str | None:
    """Return an optional string field, treating missing/blank values as absent."""
    value = row.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ScoreError(
            f"Findings {row_label} in {path}: field {field!r} must be a string, got {value!r}"
        )
    stripped = value.strip()
    return stripped or None


def _parse_finding_row(row: Mapping[str, object], row_label: str, path: Path) -> Finding:
    """Validate one finding row and convert it into a :class:`Finding`."""
    if "timestamp" not in row or row["timestamp"] is None:
        raise ScoreError(f"Findings {row_label} in {path}: missing required field 'timestamp'")
    raw_timestamp = row["timestamp"]
    if not isinstance(raw_timestamp, str):
        raise ScoreError(
            f"Findings {row_label} in {path}: field 'timestamp' must be a string, "
            f"got {raw_timestamp!r}"
        )
    text = raw_timestamp.strip()
    if not text:
        raise ScoreError(
            f"Findings {row_label} in {path}: field 'timestamp' has invalid value {raw_timestamp!r}"
        )
    date_only = bool(_DATE_ONLY_RE.match(text))
    timestamp = _parse_iso_timestamp(text, f"Findings {row_label} in {path}: field 'timestamp'")
    return Finding(
        timestamp=timestamp,
        date_only=date_only,
        service=_optional_text(row, "service", row_label, path),
        account_id=_optional_text(row, "account_id", row_label, path),
        resource_id=_optional_text(row, "resource_id", row_label, path),
    )


def _load_findings_json(path: Path) -> list[Finding]:
    """Load findings from a JSON array of objects."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ScoreError(f"Cannot read findings file {path}: {e}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ScoreError(f"Invalid JSON in findings file {path}: {e}") from None
    if not isinstance(data, list):
        raise ScoreError(f"Findings file {path} must contain a JSON array of objects")
    findings: list[Finding] = []
    for index, item in enumerate(data, start=1):
        row_label = f"row {index}"
        if not isinstance(item, dict):
            raise ScoreError(f"Findings {row_label} in {path} must be an object")
        findings.append(_parse_finding_row(item, row_label, path))
    return findings


def _load_findings_csv(path: Path) -> list[Finding]:
    """Load findings from a CSV file with a header row."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ScoreError(f"Cannot read findings file {path}: {e}") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    try:
        fieldnames = reader.fieldnames
        if fieldnames is None:
            raise ScoreError(f"Findings CSV {path} has no header row")
        normalized_fieldnames = [name.strip() for name in fieldnames]
        if "timestamp" not in normalized_fieldnames:
            raise ScoreError(f"Findings CSV {path}: header is missing required column 'timestamp'")
        reader.fieldnames = normalized_fieldnames
        findings: list[Finding] = []
        for raw_row in reader:
            row_number = reader.line_num
            row_label = f"row {row_number}"
            mapping: dict[str, object] = {}
            for key, value in raw_row.items():
                if key is None:
                    raise ScoreError(f"Findings {row_label} in {path}: too many fields")
                mapping[key] = value
            if all(value is None or not value.strip() for value in raw_row.values()):
                continue
            findings.append(_parse_finding_row(mapping, row_label, path))
    except csv.Error as e:
        raise ScoreError(f"Malformed CSV in findings file {path}: {e}") from None
    return findings


def load_findings(path: str | Path) -> list[Finding]:
    """Load detector findings from a CSV or JSON file.

    The format is chosen by extension (case-insensitive): ``.csv`` has a header
    row and ``.json`` is an array of objects. ``timestamp`` is required; the
    optional match fields are ``service``, ``account_id`` and ``resource_id``.
    Other fields are ignored.

    Args:
        path: Path to the findings file.

    Returns:
        The parsed findings in file order.

    Raises:
        ScoreError: If the file is missing, has an unsupported extension, or a
            row is malformed.
    """
    findings_path = Path(path)
    suffix = findings_path.suffix.lower()
    if suffix not in {".csv", ".json"}:
        raise ScoreError(
            f"Unsupported findings file extension for {findings_path}: expected .csv or .json"
        )
    if not findings_path.exists():
        raise ScoreError(f"Findings file not found: {findings_path}")
    if not findings_path.is_file():
        raise ScoreError(f"Findings path is not a file: {findings_path}")
    if suffix == ".csv":
        return _load_findings_csv(findings_path)
    return _load_findings_json(findings_path)


def _load_anomalies(run_dir: Path) -> list[dict[str, Any]]:
    """Read and validate the run's ``ground_truth/anomalies.json``."""
    if not run_dir.exists():
        raise ScoreError(f"Run directory not found: {run_dir}")
    if not run_dir.is_dir():
        raise ScoreError(f"Run path is not a directory: {run_dir}")
    anomalies_path = run_dir / "ground_truth" / "anomalies.json"
    if not anomalies_path.exists():
        raise ScoreError(f"Anomalies file not found: {anomalies_path}")
    try:
        text = anomalies_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ScoreError(f"Cannot read anomalies file {anomalies_path}: {e}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ScoreError(f"Invalid JSON in anomalies file {anomalies_path}: {e}") from None
    if not isinstance(data, list):
        raise ScoreError(f"Anomalies file {anomalies_path} must contain a JSON array")
    entries: list[dict[str, Any]] = []
    for index, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            raise ScoreError(f"Anomalies entry {index} in {anomalies_path} must be an object")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise ScoreError(
                f"Anomalies entry {index} in {anomalies_path}: missing or invalid 'name'"
            )
        observed = entry.get("observed")
        if not isinstance(observed, dict):
            raise ScoreError(
                f"Anomaly {name!r} in {anomalies_path} has no 'observed' block; "
                "this run was written by an older CURGen version. Rerun the "
                "simulation with this CURGen version."
            )
        entries.append(entry)
    return entries


def _load_manifest_start_time(run_dir: Path, reason: str) -> datetime:
    """Read ``manifest.json``'s ``start_time`` for an anomaly needing it."""
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise ScoreError(
            f"Cannot resolve anomaly start time for {reason}: {manifest_path} was not found"
        )
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ScoreError(f"Cannot read manifest {manifest_path}: {e}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ScoreError(f"Invalid JSON in manifest {manifest_path}: {e}") from None
    if not isinstance(data, dict):
        raise ScoreError(f"Manifest {manifest_path} must contain a JSON object")
    raw_start = data.get("start_time")
    if not isinstance(raw_start, str) or not raw_start.strip():
        raise ScoreError(
            f"Manifest {manifest_path} has no usable field 'start_time': {raw_start!r}"
        )
    return _parse_iso_timestamp(raw_start, f"Manifest {manifest_path}: field 'start_time'")


def _is_number(value: object) -> bool:
    """Whether ``value`` is a finite non-boolean JSON number."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _resolve_sim_hour(entry: Mapping[str, Any], name: str, anomalies_path: Path) -> float:
    """Resolve an anomaly's declared schedule hour, falling back to day and hour."""
    raw = entry.get("sim_hour")
    if raw is None:
        day = entry.get("day", 0)
        hour = entry.get("hour", 0)
        if not _is_number(day) or not _is_number(hour):
            raise ScoreError(
                f"Anomaly {name!r} in {anomalies_path}: cannot resolve sim_hour "
                f"(day={day!r}, hour={hour!r})"
            )
        return float(day) * 24.0 + float(hour)
    if not _is_number(raw):
        raise ScoreError(
            f"Anomaly {name!r} in {anomalies_path}: field 'sim_hour' must be a number, got {raw!r}"
        )
    return float(raw)


def _observed_string_set(
    observed: Mapping[str, Any], field: str, name: str, anomalies_path: Path
) -> frozenset[str]:
    """Return one of the observed string-list fields, defaulting to empty."""
    raw = observed.get(field)
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ScoreError(
            f"Anomaly {name!r} in {anomalies_path}: observed field {field!r} "
            "must be a list of strings"
        )
    return frozenset(raw)


def _service_tokens_for_observed(
    observed: Mapping[str, Any], name: str, anomalies_path: Path
) -> frozenset[str]:
    """Normalized service names and product codes attributed to a fired anomaly."""
    tokens: set[str] = set()
    for field in ("services", "product_codes"):
        for value in _observed_string_set(observed, field, name, anomalies_path):
            normalized = _normalize_service(value)
            if normalized:
                tokens.add(normalized)
    return frozenset(tokens)


def _service_tokens_for_expected(expected: str) -> frozenset[str]:
    """Normalized service name and product-code spellings of an expected service."""
    normalized = _normalize_service(expected)
    tokens = {normalized} if normalized else set()
    for service, product in SERVICE_PRODUCT_CODES.items():
        service_norm = _normalize_service(service)
        product_norm = _normalize_service(product)
        if normalized in {service_norm, product_norm}:
            tokens.add(service_norm)
            tokens.add(product_norm)
    return frozenset(tokens)


def _expected_affected_service(entry: Mapping[str, Any]) -> str | None:
    """Return ``expected_detection.affected_service`` when present and usable."""
    expected = entry.get("expected_detection")
    if not isinstance(expected, dict):
        return None
    value = expected.get("affected_service")
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _resolve_anomaly_start(
    entry: Mapping[str, Any],
    name: str,
    observed: Mapping[str, Any],
    anomalies_path: Path,
    run_dir: Path,
    manifest_cache: dict[str, datetime],
) -> datetime:
    """Resolve an eligible anomaly's start instant."""
    raw = observed.get("first_change_at")
    if raw is not None:
        if not isinstance(raw, str):
            raise ScoreError(
                f"Anomaly {name!r} in {anomalies_path}: observed field "
                f"'first_change_at' must be a timestamp string or null, got {raw!r}"
            )
        return _parse_iso_timestamp(
            raw,
            f"Anomaly {name!r} observed field 'first_change_at' in {anomalies_path}",
        )
    manifest_start = manifest_cache.get("start")
    if manifest_start is None:
        manifest_start = _load_manifest_start_time(run_dir, f"anomaly {name!r}")
        manifest_cache["start"] = manifest_start
    sim_hour = _resolve_sim_hour(entry, name, anomalies_path)
    return manifest_start + timedelta(hours=sim_hour)


def _finding_matches(target: _EligibleAnomaly, finding: Finding, window_hours: float) -> bool:
    """Whether a finding falls in the anomaly's window and agrees on its fields."""
    if (
        finding.service is not None
        and target.service_tokens is not None
        and _normalize_service(finding.service) not in target.service_tokens
    ):
        return False
    for value, known in (
        (finding.account_id, target.account_ids),
        (finding.resource_id, target.resource_ids),
    ):
        if value is not None and known is not None and value not in known:
            return False
    window_end = target.start + timedelta(hours=window_hours)
    if finding.date_only:
        day_start = finding.timestamp
        return day_start < window_end and day_start + _DAY > target.start
    return target.start <= finding.timestamp < window_end


def _hours_to_detect(target: _EligibleAnomaly, finding: Finding) -> float:
    """Hours from the anomaly start to the finding, never negative."""
    if finding.date_only:
        return max(0.0, (finding.timestamp - target.start).total_seconds() / 3600.0)
    return (finding.timestamp - target.start).total_seconds() / 3600.0


def score_run(
    run_dir: str | Path, findings_path: str | Path, window_hours: float = 24.0
) -> ScoreReport:
    """Score a findings file against a completed run's ground truth.

    Fired and unattributed anomalies are eligible to be detected; ``not_fired``
    anomalies are reported without counting as missed or matching findings. A
    finding matches when its time is in ``[start, start + window_hours)``, where
    ``start`` is the top of the hour the anomaly first changed cost (or,
    for a date-only finding, when its UTC day overlaps that window) and every
    optional field it supplies agrees with the anomaly's observed attribution.
    When several anomalies match, the one with the most recent start is credited.

    Args:
        run_dir: Completed run output directory containing ``ground_truth/anomalies.json``.
        findings_path: Findings file in CSV or JSON format.
        window_hours: Detection window length in hours after each anomaly start.

    Returns:
        The per-anomaly scores and aggregate metrics.

    Raises:
        ScoreError: If the run output, findings file or manifest is missing or malformed.
    """
    if not math.isfinite(window_hours) or window_hours <= 0:
        raise ScoreError(f"window_hours must be greater than 0, got {window_hours!r}")
    run_path = Path(run_dir)
    entries = _load_anomalies(run_path)
    anomalies_path = run_path / "ground_truth" / "anomalies.json"
    manifest_cache: dict[str, datetime] = {}

    names: list[str] = []
    statuses: list[AnomalyStatus] = []
    outcomes: list[float | None] = []
    targets: list[_EligibleAnomaly] = []

    for index, entry in enumerate(entries):
        name = str(entry["name"])
        observed: Mapping[str, Any] = entry["observed"]
        names.append(name)
        status = observed.get("status")
        if status == "not_fired":
            statuses.append("not_fired")
            outcomes.append(None)
            continue
        if status not in {"fired", "unattributed"}:
            raise ScoreError(
                f"Anomaly {name!r} in {anomalies_path}: observed field 'status' "
                f"has invalid value {status!r}"
            )
        start = _resolve_anomaly_start(
            entry, name, observed, anomalies_path, run_path, manifest_cache
        )
        # CUR rows are stamped at the top of the hour, so a detector quoting one can name a
        # time a little before the change itself. The window opens with that hour.
        start = start.replace(minute=0, second=0, microsecond=0)
        account_ids = _observed_string_set(observed, "account_ids", name, anomalies_path)
        resource_ids = _observed_string_set(observed, "resource_ids", name, anomalies_path)
        service_tokens: frozenset[str] | None
        if status == "fired":
            service_tokens = _service_tokens_for_observed(observed, name, anomalies_path)
        else:
            expected = _expected_affected_service(entry)
            service_tokens = None if expected is None else _service_tokens_for_expected(expected)
        target = _EligibleAnomaly(
            index=index,
            name=name,
            start=start,
            service_tokens=service_tokens,
            account_ids=account_ids or None,
            resource_ids=resource_ids or None,
        )
        targets.append(target)
        statuses.append("missed")
        outcomes.append(None)

    # Earliest first, so the report never depends on the order of the file.
    findings = sorted(load_findings(findings_path), key=lambda finding: finding.timestamp)
    false_positives = 0
    duplicates = 0
    for finding in findings:
        matching = [t for t in targets if _finding_matches(t, finding, window_hours)]
        if not matching:
            false_positives += 1
            continue
        # ``max`` keeps the first anomaly on a tie, so equal starts stay in file order.
        credited = max(matching, key=lambda target: target.start)
        if statuses[credited.index] == "detected":
            duplicates += 1
            continue
        statuses[credited.index] = "detected"
        outcomes[credited.index] = _hours_to_detect(credited, finding)

    anomalies = tuple(
        AnomalyScore(name=names[i], status=statuses[i], hours_to_detect=outcomes[i])
        for i in range(len(names))
    )
    detected = sum(1 for item in anomalies if item.status == "detected")
    missed = sum(1 for item in anomalies if item.status == "missed")
    not_fired = sum(1 for item in anomalies if item.status == "not_fired")
    eligible = detected + missed
    recall = detected / eligible if eligible else None
    precision_denominator = detected + false_positives
    precision = detected / precision_denominator if precision_denominator else None
    if recall is None or precision is None or recall + precision == 0:
        f1: float | None = None
    else:
        f1 = 2.0 * precision * recall / (precision + recall)
    if detected:
        mean_hours: float | None = (
            sum(
                item.hours_to_detect
                for item in anomalies
                if item.status == "detected" and item.hours_to_detect is not None
            )
            / detected
        )
    else:
        mean_hours = None

    return ScoreReport(
        window_hours=float(window_hours),
        anomalies=anomalies,
        detected=detected,
        missed=missed,
        not_fired=not_fired,
        false_positives=false_positives,
        duplicates=duplicates,
        recall=recall,
        precision=precision,
        f1=f1,
        mean_hours_to_detect=mean_hours,
    )
