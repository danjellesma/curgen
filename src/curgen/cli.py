"""Command-line interface for CURGen.

This module provides the CLI for running CURGen simulations. It handles
argument parsing, scenario loading, observer setup, and simulation execution.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import shlex
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import yaml

from curgen import __version__
from curgen.adjustments import resolve_adjustments
from curgen.console import (
    ProgressMode,
    ProgressReporter,
    curgen_command,
    fmt_bytes,
    fmt_count,
    fmt_money,
    fmt_wall,
)
from curgen.cur2_files import CUR2_DIRNAME, cur2_parquet_files
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.focus_files import focus_parquet_files, focus_versions_present
from curgen.input_fields import log_ignored_field_warnings
from curgen.marketplace import resolve_marketplace_subscriptions
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.parallel import JOBS_ENV_VAR, MAX_DEFAULT_JOBS, resolve_jobs
from curgen.presets import PresetError, list_presets, resolve_preset
from curgen.scenario import (
    ScenarioValidationError,
    load_scenario,
    normalize_focus_versions,
    resolve_payer_account_ids,
    resolve_scenario_path,
)
from curgen.schemas import SUPPORTED_FOCUS_VERSIONS
from curgen.score import EXIT_SCORE_THRESHOLD, ScoreError, score_run
from curgen.support import resolve_support
from curgen.tagging import resolve_tagging_policy
from curgen.templates import (
    TemplateError,
    UnknownTemplateError,
    copy_template,
    list_templates,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from curgen.scenario import ScenarioConfig

#: Re-exported from the package so the CLI, the run manifest and the
#: distribution metadata can never disagree about the version again.
VERSION = __version__

logger = logging.getLogger(__name__)

#: Exit code for a completed run that ``--strict`` rejects because a
#: diagnostic fired (output is still written, so it can be inspected).
EXIT_STRICT_DIAGNOSTICS = 3


def configure_logging(verbosity: int) -> None:
    """Route library log records to stderr with a level prefix.

    Called only from the CLI entrypoint, never at import time, so library users
    and pytest's ``caplog`` keep control of logging. stdout stays reserved for
    the run's own ``[CURGen]`` report and ``--progress`` lines.

    Args:
        verbosity: -1 for errors only, 0 for warnings (default), 1 for info,
            2 or more for debug.
    """
    level = {-1: logging.ERROR, 0: logging.WARNING, 1: logging.INFO}.get(
        verbosity, logging.DEBUG if verbosity > 1 else logging.ERROR
    )
    logging.basicConfig(
        level=level,
        stream=sys.stderr,
        format="[CURGen] %(levelname)s %(name)s: %(message)s",
        force=True,
    )


def collect_diagnostics(director: FluxDirector) -> dict[str, list[Any]]:
    """Everything in a finished run that silently changed or dropped behaviour.

    Returns:
        ``zero_match_events``: scripted events whose selector matched nothing.
        ``refused_actions``: selected resources an action declined to change.
        ``ignored_fields``: declared scenario fields the action or service never
        reads, as ``{location, field}`` entries in scenario order.
        ``event_warnings``: scripted events that silently did nothing or something
        suspect, as ``{hour, action, reason}`` entries.
        ``pricing_fallbacks``: ``(service, region, key)`` lookups that fell back
        to a default price.
    """
    return {
        "zero_match_events": list(director.zero_match_events),
        "refused_actions": list(director.refused_actions),
        "ignored_fields": list(director.ignored_fields),
        "event_warnings": list(director.event_warnings),
        "pricing_fallbacks": list(director.pricing_loader.fallbacks),
    }


def _make_run_dir_name(scenario_name: str | None) -> str:
    """Generate a unique run directory name from scenario name and timestamp.

    Args:
        scenario_name: The scenario name from the YAML config, or None.

    Returns:
        A directory name like 'scale_test_1k_resources_20240101T120000Z'.
    """
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if scenario_name:
        slug = re.sub(r"[^a-z0-9]+", "_", scenario_name.lower()).strip("_")
    else:
        slug = "curgen_run"
    return f"{slug}_{timestamp}"


def _fidelity_lines(scenario: ScenarioConfig) -> list[str]:
    """Header lines for a non-default CUR granularity (nothing for the default, hourly)."""
    cur = scenario.output.cur
    if cur.granularity == "daily":
        return ["daily rows throughout (output.cur.granularity: daily)"]
    if not cur.aggregation_enabled:
        return []
    return [f"aggregated (daily rows before the last {cur.hourly_window_days} days, hourly after)"]


def collect_notes(director: FluxDirector) -> dict[str, int]:
    """Run facts worth a line in the summary that are *not* diagnostics.

    Kept apart from :func:`collect_diagnostics` on purpose: ``--strict`` fails on any
    non-empty diagnostic, and ordinary stochastic churn on a small estate must not.
    """
    return {"stochastic_no_target": director.stochastic_skipped}


def print_header(
    scenario: ScenarioConfig,
    output_dir: Path,
    ground_truth: bool = True,
    label: str | None = None,
    notes: list[str] | None = None,
    dry_run: bool = False,
) -> None:
    """Print the compact run header; only non-default settings get a line.

    Args:
        scenario: The loaded scenario configuration.
        output_dir: The output directory path.
        ground_truth: Whether the ground-truth answer key will be written.
        label: Display name override (e.g. ``"startup (preset)"``).
        notes: Extra lines, e.g. how many events a ``--days`` override dropped.
        dry_run: Whether this is a ``--dry-run`` preview.
    """
    sim = scenario.simulation
    end = sim.start_date + timedelta(hours=sim.duration_hours)
    days = sim.duration_hours / 24
    days_text = f"{days:g} day{'s' if days != 1 else ''}"
    regions: set[str] = set()
    for account in sim.accounts:
        regions.update(account.regions)
    title = label or scenario.scenario_name or "(unnamed scenario)"
    suffix = "  (dry run, nothing will be written)" if dry_run else ""
    print(f"CURGen v{VERSION}  {title}{suffix}")
    rows: list[tuple[str, str]] = [
        ("Period", f"{sim.start_date:%Y-%m-%d} to {end:%Y-%m-%d} ({days_text})"),
        (
            "Estate",
            f"{len(sim.accounts)} account{'s' if len(sim.accounts) != 1 else ''}, "
            f"{len(regions)} region{'s' if len(regions) != 1 else ''}",
        ),
        ("Seed", str(scenario.seed)),
        ("Output", str(output_dir)),
    ]
    for line in _fidelity_lines(scenario):
        rows.append(("Fidelity", line))
    if scenario.output.focus_enabled:
        versions = ", ".join(f"v{version}" for version in scenario.output.focus_versions)
        granularity = " (daily rows)" if scenario.output.focus_granularity == "daily" else ""
        rows.append(("FOCUS", f"{versions} Parquet will also be written{granularity}"))
    if not ground_truth:
        rows.append(("Ground truth", "off (CUR only)"))
    for key, value in rows:
        print(f"  {key:<13}{value}")
    for note in notes or []:
        print(f"  Note: {note}")
    print()


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def summarize_spend(output_dir: Path) -> dict[str, Any] | None:
    """Row count, total unblended cost and top-3 services of a run, via DuckDB.

    Returns:
        ``{"rows", "total", "top"}`` with ``top`` a list of ``(service, cost)``, or
        ``None`` if the run wrote no CUR 2.0 files. AWS Marketplace spend is listed
        under the product name rather than the opaque product code.
    """
    files = cur2_parquet_files(output_dir)
    if not files:
        return None
    listing = ", ".join("'" + str(f).replace("'", "''") + "'" for f in files)
    conn = duckdb.connect()
    try:
        source = f"read_parquet([{listing}], hive_partitioning=false)"
        row = conn.execute(
            f"SELECT count(*), coalesce(sum(line_item_unblended_cost), 0) FROM {source}"
        ).fetchone()
        # Adjustment rows carry no service spend of their own: a credit or tax
        # line names the product code it corrects, so ranking services by them
        # would invent a winner. They still count in the net total above.
        # Marketplace product codes are opaque listing IDs, so those rows are
        # labelled with the listing's name instead.
        top = conn.execute(
            "SELECT coalesce("
            "CASE WHEN bill_billing_entity = 'AWS Marketplace' "
            "THEN nullif(product['product_name'], '') END, "
            "product_servicecode, line_item_product_code, 'unknown') AS svc, "
            f"sum(line_item_unblended_cost) AS cost FROM {source} "
            "WHERE coalesce(line_item_line_item_type, '') NOT IN ('Credit', 'Refund', 'Tax') "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 3"
        ).fetchall()
    finally:
        conn.close()
    assert row is not None
    return {
        "rows": int(row[0]),
        "total": float(row[1]),
        "top": [(str(s), float(c or 0)) for s, c in top],
    }


def query_example(output_dir: Path) -> str:
    """A ready-to-paste ``curgen query`` command for the run."""
    sql = (
        "SELECT product_servicecode, round(sum(line_item_unblended_cost), 2) AS cost "
        "FROM cur2 GROUP BY 1 ORDER BY cost DESC LIMIT 10"
    )
    return f"{curgen_command()} query {shlex.quote(str(output_dir))} {shlex.quote(sql)}"


def print_completion(
    output_dir: Path,
    total_resources: int,
    events_scheduled: int,
    events_executed: int,
    diagnostics: dict[str, list[Any]],
    ground_truth: bool = True,
    *,
    phases: tuple[float, float, float] = (0.0, 0.0, 0.0),
    duration_hours: int = 0,
    notes: dict[str, int] | None = None,
) -> None:
    """Print the end-of-run summary.

    Args:
        output_dir: The output directory path.
        total_resources: Total number of resources created during simulation.
        events_scheduled: Number of scripted events in the compiled scenario.
        events_executed: Number of scripted events the director actually ran.
        diagnostics: Output of :func:`collect_diagnostics`; shown only when non-zero.
        ground_truth: Whether the ground-truth answer key was written.
        phases: ``(setup, simulate, write)`` wall seconds.
        duration_hours: Simulated hours, for the average monthly spend.
        notes: Output of :func:`collect_notes`.
    """
    setup, simulate, write = phases
    total_wall = setup + simulate + write
    print()
    print(
        f"Done in {fmt_wall(total_wall)}  "
        f"(setup {fmt_wall(setup)}, simulate {fmt_wall(simulate)}, write {fmt_wall(write)})"
    )
    spend = summarize_spend(output_dir)
    size = fmt_bytes(_dir_size(output_dir))
    print(f"  {'Resources':<13}{fmt_count(total_resources)}")
    if spend is not None:
        print(f"  {'CUR rows':<13}{fmt_count(spend['rows'])}  ({size} on disk)")
        total = spend["total"]
        monthly = total / duration_hours * 730 if duration_hours else 0.0
        print(f"  {'Spend':<13}{fmt_money(total)} total, about {fmt_money(monthly)}/month")
        if spend["top"] and total > 0:
            top = ", ".join(
                f"{svc} {fmt_money(cost)} ({cost / total:.0%})" for svc, cost in spend["top"]
            )
            print(f"  {'Top services':<13}{top}")
    else:
        print(f"  {'Output size':<13}{size}")

    zero_match = len(diagnostics["zero_match_events"])
    refused = len(diagnostics["refused_actions"])
    ignored = len(diagnostics["ignored_fields"])
    event_warnings = len(diagnostics["event_warnings"])
    fallbacks = len(diagnostics["pricing_fallbacks"])
    if zero_match or refused:
        print(
            f"  Scripted events: {events_scheduled} scheduled, {events_executed} executed, "
            f"{zero_match} matched no resources, {refused} refused on a selected resource"
        )
    if ignored:
        print(f"  Ignored fields: {ignored} (declared fields the action or service never reads)")
    if event_warnings:
        print(
            f"  Event warnings: {event_warnings} (scripted events that did nothing or looked off)"
        )
    if fallbacks:
        print(f"  Pricing fallbacks: {fallbacks} (a price fell back to a default; see warnings)")
    skipped = (notes or {}).get("stochastic_no_target", 0)
    if skipped:
        noun = "removal" if skipped == 1 else "removals"
        print(f"  Stochastic churn: {skipped} random {noun} found nothing eligible")
    if not ground_truth:
        print("  Ground truth: off (CUR-only run)")
    print(f"  {'Output':<13}{output_dir.absolute()}")
    if spend is not None:
        print()
        print("Try it:")
        print(f"  {query_example(output_dir.absolute())}")


def _drop_entries_past(raw: dict[str, Any], limit: int) -> list[str]:
    """Remove from a raw scenario everything that starts at or after hour ``limit``.

    The loader rejects these entries, because in a scenario as written they are mistakes.
    An entry with an unreadable hour is kept, so the loader can describe the problem.

    Args:
        raw: The parsed scenario YAML, changed in place.
        limit: The first simulation hour past the new end.

    Returns:
        How many entries of each kind were removed, such as ``"2 anomalies"``. Kinds that
        lost nothing are left out.
    """

    def starts_in_time(entry: Any, hour_key: str) -> bool:
        if not isinstance(entry, dict):
            return True
        day, hour = entry.get("day", 0), entry.get(hour_key, 0)
        if not isinstance(day, int) or not isinstance(hour, int):
            return True
        return day * 24 + hour < limit

    traffic = raw.get("traffic")
    kinds: list[tuple[str, str, str, list[tuple[Any, str]]]] = [
        ("scripted event", "scripted events", "hour", [(raw, "scripted_events")]),
        ("anomaly", "anomalies", "hour", [(raw, "anomalies")]),
        (
            "traffic flow",
            "traffic flows",
            "start_hour",
            [(traffic, "inter_az"), (traffic, "inter_region")],
        ),
        (
            "Marketplace subscription",
            "Marketplace subscriptions",
            "start_hour",
            [(raw, "marketplace_subscriptions")],
        ),
    ]
    dropped: list[str] = []
    for singular, plural, hour_key, places in kinds:
        count = 0
        for section, key in places:
            entries = section.get(key) if isinstance(section, dict) else None
            if isinstance(entries, list):
                section[key] = [e for e in entries if starts_in_time(e, hour_key)]
                count += len(entries) - len(section[key])
        if count:
            dropped.append(f"{count} {singular if count == 1 else plural}")
    return dropped


def apply_overrides(
    scenario_path: str,
    days: int | None,
    start: str | None,
) -> tuple[ScenarioConfig, list[str]]:
    """Load a scenario, applying ``--days`` / ``--start`` *before* patterns compile.

    ``load_scenario`` compiles patterns and anomalies into scripted events using the
    scenario's own duration, so overriding the config afterwards would leave a shortened
    run with events past its end, or a lengthened one with its patterns cut off at the
    old duration. Instead the YAML is patched first and then loaded normally.

    Scripted events, anomalies, traffic flows and Marketplace subscriptions that start at
    or after a shortened end are dropped (and counted in the returned notes) instead of
    failing validation.

    Raises:
        FileNotFoundError, ScenarioValidationError: as :func:`load_scenario`.
    """
    if days is None and start is None:
        return load_scenario(scenario_path), []

    path = resolve_scenario_path(scenario_path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ScenarioValidationError(scenario_path, [f"Invalid YAML syntax: {e}"]) from e
    if not isinstance(raw, dict) or not isinstance(raw.get("simulation"), dict):
        return load_scenario(scenario_path), []  # let the loader describe the problem

    sim = raw["simulation"]
    notes: list[str] = []
    if start is not None:
        sim["start_date"] = f"{start}T00:00:00"
    if days is not None:
        if "duration_days" in sim:
            del sim["duration_days"]
        sim["duration_hours"] = days * 24
        limit = days * 24
        dropped = _drop_entries_past(raw, limit)
        if dropped:
            notes.append(f"--days {days} dropped {', '.join(dropped)} starting past the new end")

    with tempfile.TemporaryDirectory(prefix="curgen-") as tmp:
        patched = Path(tmp) / path.name
        patched.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        try:
            return load_scenario(str(patched)), notes
        except ScenarioValidationError as e:
            raise ScenarioValidationError(scenario_path, e.errors) from e


def run_simulation(
    scenario_path: str,
    output_dir: str,
    fidelity: str | None = None,
    dry_run: bool = False,
    seed: int | None = None,
    progress: bool | None = None,
    strict: bool = False,
    ground_truth: bool | None = None,
    focus: bool | None = None,
    focus_versions: Sequence[str] | None = None,
    focus_granularity: str | None = None,
    cur_granularity: str | None = None,
    split_cost_allocation: bool | None = None,
    restated_bill: bool | None = None,
    *,
    quiet: bool = False,
    days: int | None = None,
    start: str | None = None,
    label: str | None = None,
    cadence: str | None = None,
    jobs: int | None = None,
) -> int:
    """Run a CURGen simulation.

    Loads the scenario, creates the FluxDirector with registered observers,
    runs the simulation, and reports results.

    Args:
        scenario_path: Path to the scenario YAML file.
        output_dir: Output directory for generated data.
        fidelity: ``"full"`` (hourly throughout) or ``"aggregated"`` (daily rows
            before the last ``output.cur.hourly_window_days`` days). ``None``
            (the default) defers to the scenario's
            ``output.cur.aggregation_enabled``, which defaults to off.
        dry_run: Show configuration without running simulation.
        seed: Optional seed override for deterministic generation.
        progress: ``None`` (default) shows a live bar on a TTY and a few milestone lines
            otherwise; ``True`` forces plain progress lines on a non-TTY; ``False`` shows none.
        strict: Exit with :data:`EXIT_STRICT_DIAGNOSTICS` if any diagnostic
            fired (a scripted event matched nothing or did nothing, an ignored
            field, a refused action, or a price fell back to a default). Output
            is still written.
        ground_truth: Whether to emit the ground-truth JSONL answer key.
            ``True`` forces it on, ``False`` forces it off, and ``None``
            (the default) defers to the scenario's
            ``output.ground_truth_enabled``.
        focus: Whether to also emit FOCUS Parquet under ``focus/``.
            ``None`` (the default) defers to ``output.focus_enabled``, which
            defaults to off.
        focus_versions: FOCUS spec versions to write. ``None`` (the default)
            keeps the scenario's ``output.focus_versions`` (``["1.5"]`` unless
            set). A non-``None`` value replaces that list and, when ``focus`` is
            also ``None``, implies FOCUS output. An explicit ``--no-focus``
            (``focus=False``) still wins.
        focus_granularity: ``"hourly"`` or ``"daily"`` FOCUS rows. ``None``
            (the default) keeps ``output.focus_granularity``. A non-``None``
            value overrides it and, when ``focus`` is also ``None``, implies
            FOCUS output. An explicit ``--no-focus`` still wins.
        cur_granularity: ``"hourly"`` or ``"daily"`` CUR 2.0 rows. ``None``
            (the default) keeps ``output.cur.granularity``, which is
            ``"hourly"`` unless set. A non-``None`` value overrides it;
            ``"daily"`` rolls every hourly row up to its UTC day in every
            period and wins over ``fidelity``.
        split_cost_allocation: Whether to render CUR 2.0 split cost allocation
            rows for EKS and ECS container hosts. ``None`` (the default) keeps
            ``output.split_cost_allocation``, which defaults to off. ``True``
            turns it on and ``False`` forces it off, whichever the scenario
            says; the rows carry zero cost, so invoice totals do not move.
        restated_bill: Whether to write dated restatement executions of each
            billing period in the AWS "create new" layout. ``None`` (the
            default) keeps ``output.cur.restated_bill.enabled``, which defaults
            to off; ``True`` enables it and ``False`` forces it off. The other
            restatement settings come from ``output.cur.restated_bill``.
        quiet: Print nothing but errors and the final output path.
        days: Override the simulated duration, in days.
        start: Override ``simulation.start_date`` (``YYYY-MM-DD``).
        label: Display name for the header (e.g. the preset name).
        cadence: Optional ``"none"`` or ``"business"`` override for
            ``demand.cadence.profile``. ``"business"`` also enables demand.
        jobs: Worker threads for rendering CUR 2.0 and FOCUS files. ``None``
            (the default) uses :func:`curgen.parallel.resolve_jobs`'s default.
            The output is identical for every value.

    Returns:
        Exit code (0 for success, non-zero for failure).
    """
    t0 = time.monotonic()
    # Load and validate scenario
    try:
        scenario, override_notes = apply_overrides(scenario_path, days, start)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except ScenarioValidationError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    # Apply CLI overrides
    if seed is not None:
        scenario.seed = seed

    # An explicit --cadence overrides demand.cadence.profile. Selecting business also enables
    # demand, so the flag works on scenarios that turned the curve off.
    if cadence is not None:
        if cadence == "business":
            scenario.demand.cadence.profile = "business"
            scenario.demand.enabled = True
        elif cadence == "none":
            scenario.demand.cadence.profile = "none"
        else:
            raise ValueError(f"Unknown cadence {cadence!r}; supported: none, business")

    # An explicit --fidelity overrides the scenario's output.cur.aggregation_enabled.
    if fidelity is not None:
        scenario.output.cur.aggregation_enabled = fidelity == "aggregated"

    # Explicit CLI flags override the scenario's output.ground_truth_enabled.
    if ground_truth is not None:
        scenario.output.ground_truth_enabled = ground_truth

    # --focus-version replaces the scenario's list. Naming a version is a request
    # to write it, so it implies --focus; an explicit --no-focus still wins below.
    if focus_versions is not None:
        scenario.output.focus_versions = normalize_focus_versions(focus_versions)
        if focus is None:
            scenario.output.focus_enabled = True
    if focus_granularity is not None:
        if focus_granularity not in ("hourly", "daily"):
            raise ValueError(
                f"Unknown FOCUS granularity {focus_granularity!r}; supported: hourly, daily"
            )
        scenario.output.focus_granularity = "daily" if focus_granularity == "daily" else "hourly"
        if focus is None:
            scenario.output.focus_enabled = True
    if focus is not None:
        scenario.output.focus_enabled = focus

    if cur_granularity is not None:
        if cur_granularity not in ("hourly", "daily"):
            raise ValueError(
                f"Unknown CUR granularity {cur_granularity!r}; supported: hourly, daily"
            )
        scenario.output.cur.granularity = "daily" if cur_granularity == "daily" else "hourly"

    if split_cost_allocation is not None:
        scenario.output.split_cost_allocation = split_cost_allocation
    if restated_bill is not None:
        scenario.output.cur.restated_bill.enabled = restated_bill

    write_ground_truth = scenario.output.ground_truth_enabled
    base_output = Path(output_dir)
    shown_label = label or scenario.scenario_name

    # Dry run mode - show configuration and exit
    if dry_run:
        log_ignored_field_warnings(scenario)
        if not quiet:
            print_header(
                scenario,
                base_output / _make_run_dir_name(scenario.scenario_name),
                write_ground_truth,
                label=shown_label,
                notes=override_notes,
                dry_run=True,
            )
        return 0

    # Prepare output directory - each run gets its own subdirectory
    run_dir_name = _make_run_dir_name(scenario.scenario_name)
    output_path = base_output / run_dir_name
    try:
        output_path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"Error: Cannot create output directory: {e}", file=sys.stderr)
        return 1

    # Print simulation header
    if not quiet:
        print_header(
            scenario,
            output_path,
            write_ground_truth,
            label=shown_label,
            notes=override_notes,
        )

    # Create the FluxDirector
    try:
        director = FluxDirector(
            scenario=scenario,
            output_dir=output_path,
            scenario_path=scenario_path,
        )
    except FileNotFoundError as e:
        print(f"Error: Pricing data not found: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error: Failed to initialize director: {e}", file=sys.stderr)
        return 1

    # Create and register observers
    cur_observer = CUR2Observer(
        output_dir=output_path,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
        commitment_ledger=director.commitment_ledger,
        jobs=jobs,
    )
    director.add_observer(cur_observer)

    if scenario.output.focus_enabled:
        director.add_observer(
            FocusObserver(
                output_dir=output_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
                jobs=jobs,
            )
        )

    if write_ground_truth:
        ground_truth_observer = GroundTruthObserver(
            output_dir=output_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
            adjustments=resolve_adjustments(scenario),
            simulation=scenario.simulation,
            discount=resolve_discount(scenario),
            support=resolve_support(scenario),
            tagging_policy=resolve_tagging_policy(scenario),
        )
        if scenario.anomalies:
            ground_truth_observer.set_anomaly_definitions(scenario.anomalies)
        director.add_observer(ground_truth_observer)

    # Progress: live bar on a TTY, plain milestone lines otherwise. The reporter always
    # runs (even when silent) because the summary needs its setup/simulate/write timings.
    mode: ProgressMode
    if quiet or progress is False:
        mode = "off"
    elif sys.stdout.isatty() and progress is not True:
        mode = "live"
    else:
        mode = "plain"
    reporter = ProgressReporter(
        mode,
        scenario.simulation.start_date,
        lambda: len(director.world.get_all_resources()),
    )
    reporter.t_begin = t0
    director.progress_callback = reporter

    # Run the simulation
    try:
        director.run()
    except Exception as e:
        reporter.finish()
        print(f"\nError: Simulation failed: {e}", file=sys.stderr)
        return 1
    reporter.finish()

    # Get simulation statistics
    total_resources = len(director.world.get_all_resources())
    diagnostics = collect_diagnostics(director)

    if quiet:
        print(output_path.absolute())
    else:
        print_completion(
            output_path,
            total_resources,
            events_scheduled=len(scenario.scripted_events),
            events_executed=director.total_events_executed,
            diagnostics=diagnostics,
            ground_truth=write_ground_truth,
            phases=reporter.phases(),
            duration_hours=scenario.simulation.duration_hours,
            notes=collect_notes(director),
        )

    if strict and any(diagnostics.values()):
        print(
            "Error: --strict: run completed with diagnostics "
            f"({len(diagnostics['zero_match_events'])} zero-match events, "
            f"{len(diagnostics['refused_actions'])} refused actions, "
            f"{len(diagnostics['ignored_fields'])} ignored fields, "
            f"{len(diagnostics['event_warnings'])} event warnings, "
            f"{len(diagnostics['pricing_fallbacks'])} pricing fallbacks); "
            "see warnings above and manifest.json",
            file=sys.stderr,
        )
        return EXIT_STRICT_DIAGNOSTICS

    return 0


def run_query(
    run_output_dir: str,
    sql: str | None,
    sql_file: str | None,
) -> int:
    """Run an ad-hoc SQL query over a run's CUR 2.0 (and FOCUS, if present) output.

    Registers every CUR 2.0 Parquet file under ``<run_output_dir>/cur2/`` as one
    DuckDB view named ``cur2``. For each FOCUS version the run wrote, it
    registers every monthly partition under a versioned view (for
    example ``focus_v1_5``), and points ``focus`` at the highest version present, so
    queries can be written as plain SQL (``SELECT ... FROM cur2 GROUP BY ...``)
    without knowing the underlying file layout. Filenames come from
    :mod:`curgen.focus_files`, the same module the observer writes with.

    Args:
        run_output_dir: Path to a single run's output directory (the directory
            containing ``cur2/``, e.g. ``output/my_scenario_20240101T120000Z``).
        sql: The SQL query to execute, or None if sql_file is given instead.
        sql_file: Path to a file containing the SQL query, or None if sql is given.

    Returns:
        Exit code (0 for success, non-zero for failure).
    """
    run_dir = Path(run_output_dir)
    cur2_files = cur2_parquet_files(run_dir)

    if not cur2_files:
        print(
            f"Error: No CUR 2.0 output found under {run_dir / CUR2_DIRNAME}. "
            f"Check that '{run_output_dir}' is a CURGen run output directory "
            f"(the directory containing 'cur2/'), and that the run has completed.",
            file=sys.stderr,
        )
        return 1

    if sql is not None and sql_file is not None:
        print("Error: Provide either a SQL string or --file, not both.", file=sys.stderr)
        return 1

    if sql_file is not None:
        try:
            query_text = Path(sql_file).read_text()
        except OSError as e:
            print(f"Error: Cannot read SQL file: {e}", file=sys.stderr)
            return 1
    elif sql is not None:
        query_text = sql
    else:
        print("Error: Provide a SQL query or --file <sql_file>.", file=sys.stderr)
        return 1

    def _quote_path(path: Path) -> str:
        return str(path).replace("'", "''")

    conn = duckdb.connect()
    # Every CURGen timestamp is UTC. DuckDB's default session zone is the
    # host's, which would print 2024-01-01T00:00Z as 2023-12-31 19:00-05 and
    # shift date_trunc / strftime buckets by the host's offset.
    conn.execute("SET TimeZone='UTC'")
    # hive_partitioning=false: a KEY=value directory must not become an extra
    # column, so the view has exactly the pinned CUR 2.0 schema.
    cur2_list = ", ".join(f"'{_quote_path(path)}'" for path in cur2_files)
    conn.execute(
        f"CREATE VIEW cur2 AS SELECT * FROM read_parquet([{cur2_list}], hive_partitioning=false)"
    )

    focus_versions = focus_versions_present(run_dir)
    for version in focus_versions:
        # Same partition-discovery rule as ``cur2``: ``BILLING_PERIOD=...``
        # must not leak into the view as a column.
        files = focus_parquet_files(run_dir, version)
        focus_list = ", ".join(f"'{_quote_path(path)}'" for path in files)
        view = f"focus_v{version.replace('.', '_')}"
        conn.execute(
            f"CREATE VIEW {view} AS SELECT * FROM read_parquet([{focus_list}], "
            f"hive_partitioning=false)"
        )
    if focus_versions:
        # ``focus_versions_present`` is in canonical order, so its last entry is
        # the highest version the run wrote.
        latest_files = focus_parquet_files(run_dir, focus_versions[-1])
        focus_list = ", ".join(f"'{_quote_path(path)}'" for path in latest_files)
        conn.execute(
            f"CREATE VIEW focus AS SELECT * FROM read_parquet([{focus_list}], "
            f"hive_partitioning=false)"
        )

    try:
        result = conn.sql(query_text)
        if result is not None:
            print(result)
    except duckdb.Error as e:
        print(f"Error: Query failed: {e}", file=sys.stderr)
        return 1

    return 0


def run_score(
    run_dir: str,
    findings_file: str,
    window_hours: float = 24.0,
    as_json: bool = False,
    min_recall: float | None = None,
    min_precision: float | None = None,
) -> int:
    """Score a findings file against a completed run's ground truth.

    Prints the report (text or JSON) to stdout, then checks any requested
    minimum thresholds.

    Args:
        run_dir: Completed run output directory.
        findings_file: Findings file in CSV or JSON format.
        window_hours: Detection window length in hours after each anomaly start.
        as_json: Print the report as JSON instead of text.
        min_recall: Minimum required recall, or ``None`` to skip the check.
        min_precision: Minimum required precision, or ``None`` to skip the check.

    Returns:
        0 on success, 1 for invalid input, or :data:`EXIT_SCORE_THRESHOLD` when
        a requested threshold is not met.
    """
    try:
        report = score_run(run_dir, findings_file, window_hours)
    except ScoreError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(report.format_text())

    failed = False
    if min_recall is not None:
        if report.recall is None:
            print(
                f"Error: --min-recall {min_recall:g} cannot be met: recall is "
                "undefined because there are no eligible anomalies",
                file=sys.stderr,
            )
            failed = True
        elif report.recall < min_recall:
            print(
                f"Error: recall {report.recall:.4f} is below --min-recall {min_recall:g}",
                file=sys.stderr,
            )
            failed = True
    if min_precision is not None:
        if report.precision is None:
            print(
                f"Error: --min-precision {min_precision:g} cannot be met: precision is "
                "undefined because there are no findings to evaluate",
                file=sys.stderr,
            )
            failed = True
        elif report.precision < min_precision:
            print(
                f"Error: precision {report.precision:.4f} is below "
                f"--min-precision {min_precision:g}",
                file=sys.stderr,
            )
            failed = True
    return EXIT_SCORE_THRESHOLD if failed else 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the full ``curgen`` argument parser.

    Kept separate from :func:`main` so that ``scripts/gen_docs.py`` can introspect every
    flag, its choices, its default and its help text without spawning a subprocess or
    scraping source. ``docs/reference/cli.md`` is generated from this.

    Returns:
        A parser with the top-level flags plus the ``run``, ``score``, ``query``,
        ``presets`` and ``new`` subcommands.
    """
    parser = argparse.ArgumentParser(
        prog="curgen",
        description="Generate synthetic AWS cost and usage datasets for testing FinOps/cost tooling",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # 'run' subcommand
    run_parser = subparsers.add_parser(
        "run",
        help="Run a simulation from a scenario file",
    )
    source = run_parser.add_mutually_exclusive_group()
    source.add_argument(
        "--scenario",
        type=str,
        default=None,
        help="Path to scenario YAML file (give this or --preset)",
    )
    source.add_argument(
        "--preset",
        type=str,
        default=None,
        metavar="NAME",
        help="Run a bundled preset by name (see 'curgen presets'); give this or --scenario",
    )
    run_parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Override the simulated duration, in days (1-365)",
    )
    run_parser.add_argument(
        "--start",
        type=str,
        default=None,
        metavar="YYYY-MM-DD",
        help="Override the simulation start date",
    )
    run_parser.add_argument(
        "--output",
        type=str,
        default="./output",
        help="Output directory (default: ./output)",
    )
    run_parser.add_argument(
        "--jobs",
        "-j",
        type=int,
        default=None,
        metavar="N",
        help=(
            f"Worker threads for rendering CUR 2.0 and FOCUS files. Output is identical for "
            f"every value. Default: ${JOBS_ENV_VAR} if set, else the available CPUs, at most "
            f"{MAX_DEFAULT_JOBS}"
        ),
    )
    run_parser.add_argument(
        "--fidelity",
        type=str,
        choices=["full", "aggregated"],
        default=None,
        help=(
            "CUR granularity: 'full' is hourly throughout; 'aggregated' rolls usage before the "
            "last output.cur.hourly_window_days days up to daily rows. Default: the scenario's "
            "output.cur.aggregation_enabled, which is off unless set"
        ),
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show configuration without running simulation",
    )
    run_parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Override the random seed from the scenario file",
    )
    run_parser.add_argument(
        "--cadence",
        type=str,
        choices=["none", "business"],
        default=None,
        help=(
            "Override demand.cadence.profile: 'business' (the default) uses the smooth, "
            "time-zone-aware business-hours curve and enables demand; 'none' switches to the "
            "three-block UTC curve. Default: the scenario's demand.cadence.profile, which is "
            "business unless set"
        ),
    )
    run_parser.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Progress display. Default: a live in-place bar when stdout is a terminal, a few "
            "plain milestone lines otherwise. --progress forces plain lines even when piped; "
            "--no-progress turns progress off"
        ),
    )
    run_parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            f"Exit {EXIT_STRICT_DIAGNOSTICS} if the run silently degraded: a scripted event "
            "matched no resources or had no effect, an action refused a resource it selected, "
            "a field was ignored, or a price fell back to a default"
        ),
    )
    run_parser.add_argument(
        "--no-ground-truth",
        dest="ground_truth",
        action="store_false",
        default=None,
        help=(
            "Skip ground-truth JSONL generation and emit CUR only. Saves the "
            "per-hour full re-pricing of every resource (~27%% of runtime)"
        ),
    )
    run_parser.add_argument(
        "--ground-truth",
        dest="ground_truth",
        action="store_true",
        help="Force ground-truth output on, overriding output.ground_truth_enabled: false",
    )
    run_parser.add_argument(
        "--focus",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Also emit FOCUS Parquet under focus/ (--no-focus to force it off). "
            "Versions come from output.focus_versions / --focus-version, default 1.5. "
            "Default: the scenario's output.focus_enabled, which is off unless set"
        ),
    )
    run_parser.add_argument(
        "--focus-version",
        dest="focus_versions",
        action="append",
        choices=SUPPORTED_FOCUS_VERSIONS,
        default=None,
        metavar="VERSION",
        help=(
            "FOCUS spec version to write; repeat for more than one "
            "(e.g. --focus-version 1.4 --focus-version 1.5). Implies --focus "
            "unless --no-focus is given. Default: the scenario's output.focus_versions, "
            "which is 1.5 (latest) unless set"
        ),
    )
    run_parser.add_argument(
        "--focus-granularity",
        choices=("hourly", "daily"),
        default=None,
        help=(
            "FOCUS row granularity. daily rolls every one-hour charge period up to its "
            "UTC day; one-off and longer rows are unchanged. Implies --focus unless "
            "--no-focus is given. Default: the scenario's output.focus_granularity, "
            "which is hourly unless set"
        ),
    )
    run_parser.add_argument(
        "--cur-granularity",
        choices=("hourly", "daily"),
        default=None,
        help=(
            "CUR 2.0 row granularity. daily rolls every one-hour row up to its UTC day in "
            "every period, including commitment-covered and split cost allocation rows, and "
            "takes precedence over --fidelity aggregated and output.cur.hourly_window_days. "
            "One-off and longer rows are unchanged. Default: the scenario's "
            "output.cur.granularity, which is hourly unless set"
        ),
    )
    run_parser.add_argument(
        "--split-cost-allocation",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Render CUR 2.0 split cost allocation rows for EKS node groups and EC2 "
            "instances tagged ecs-cluster: one zero-cost AmazonEKS/AmazonECS row per "
            "synthesized pod or task per vCPU and GB hour, with the split_line_item_* "
            "columns filled. FOCUS output splits each host charge into one row per pod or "
            "task, plus one for unused capacity. Totals are unchanged. "
            "--no-split-cost-allocation forces it off. Default: the scenario's "
            "output.split_cost_allocation, which is off unless set"
        ),
    )
    run_parser.add_argument(
        "--restated-bill",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Write dated restatement executions of each billing period in the AWS "
            "'create new' layout (--no-restated-bill forces it off). The other "
            "settings live in output.cur.restated_bill. Default: the scenario's "
            "output.cur.restated_bill.enabled, which is off unless set"
        ),
    )
    run_parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="More log output on stderr (-v info, -vv debug)",
    )
    run_parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Only log errors on stderr",
    )

    # 'presets' subcommand
    presets_parser = subparsers.add_parser(
        "presets",
        help="List the bundled presets you can run with 'curgen run --preset NAME'",
    )
    presets_parser.add_argument(
        "--json",
        action="store_true",
        help="Machine-readable output",
    )

    # 'new' subcommand
    new_parser = subparsers.add_parser(
        "new",
        help="Start a scenario file from a template (with no arguments, list the templates)",
    )
    new_parser.add_argument(
        "template",
        nargs="?",
        default=None,
        help="Template to copy; omit to list the templates",
    )
    new_parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="File to write (default: TEMPLATE.yaml in the current directory)",
    )
    new_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite PATH if it already exists",
    )
    new_parser.add_argument(
        "--json",
        action="store_true",
        help="List the templates as JSON (only without TEMPLATE)",
    )

    # 'query' subcommand
    query_parser = subparsers.add_parser(
        "query",
        help="Run an ad-hoc SQL query over a run's CUR 2.0 output via DuckDB",
    )
    query_parser.add_argument(
        "run_output_dir",
        type=str,
        help="Path to a run's output directory (containing 'cur2/')",
    )
    query_parser.add_argument(
        "sql",
        type=str,
        nargs="?",
        default=None,
        help='SQL query to run, e.g. "SELECT * FROM cur2 LIMIT 10" (omit if using --file)',
    )
    query_parser.add_argument(
        "--file",
        dest="sql_file",
        type=str,
        default=None,
        help="Path to a file containing the SQL query, as an alternative to passing SQL inline",
    )

    # 'score' subcommand
    score_parser = subparsers.add_parser(
        "score",
        help="Score a detector's findings against a run's ground truth",
    )
    score_parser.add_argument(
        "run_dir",
        type=str,
        help="Path to a completed run output directory",
    )
    score_parser.add_argument(
        "findings_file",
        type=str,
        help="Findings file (.csv or .json) with detector findings",
    )
    score_parser.add_argument(
        "--window-hours",
        type=float,
        default=24.0,
        help="Detection window after each anomaly start, in hours (default: 24)",
    )
    score_parser.add_argument(
        "--json",
        action="store_true",
        help="Machine-readable output",
    )
    score_parser.add_argument(
        "--min-recall",
        type=float,
        default=None,
        help=(
            f"Minimum recall (0-1); exit {EXIT_SCORE_THRESHOLD} when recall is null "
            "or below this threshold"
        ),
    )
    score_parser.add_argument(
        "--min-precision",
        type=float,
        default=None,
        help=(
            f"Minimum precision (0-1); exit {EXIT_SCORE_THRESHOLD} when precision "
            "is null or below this threshold"
        ),
    )

    return parser


def _quick_start() -> str:
    """The short guide shown by a bare ``curgen``, in the form the user can paste."""
    cmd = curgen_command()
    presets = f"{cmd} presets"
    run = f"{cmd} run --preset startup"
    new = f"{cmd} new"
    width = len(run) + 2
    return f"""\
CURGen v{VERSION} - synthetic AWS Cost and Usage Reports

Quick start:
  {presets:<{width}}see the ready-made estates
  {run:<{width}}generate one (writes to ./output)
  {new:<{width}}start your own scenario from a template
  {cmd} query ./output/<run> "SELECT product_servicecode, sum(line_item_unblended_cost)
      FROM cur2 GROUP BY 1 ORDER BY 2 DESC"

More: {cmd} run --help | {cmd} --help
"""


def print_presets(as_json: bool) -> int:
    """Print the preset catalog as a table grouped by category, or as JSON."""
    try:
        presets = list_presets()
    except PresetError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps([p.to_dict() for p in presets], indent=2))
        return 0
    if not presets:
        print("No presets are bundled.")
        return 0
    name_w = max(len(p.name) for p in presets)
    team_w = max(len(p.team) for p in presets)
    money = [fmt_money(p.monthly_spend_usd) + "/mo" for p in presets]
    money_w = max(len(m) for m in money)
    res_w = max(len(fmt_count(p.resources)) for p in presets)
    last_category = None
    for preset, spend in zip(presets, money, strict=True):
        if preset.category != last_category:
            if last_category is not None:
                print()
            print(f"{preset.category.capitalize()} presets")
            last_category = preset.category
        print(
            f"  {preset.name:<{name_w}}  {preset.team:<{team_w}}  {spend:>{money_w}}  "
            f"{fmt_count(preset.resources):>{res_w}} resources  {preset.summary}"
        )
    print()
    print(
        f"Run one: {curgen_command()} run --preset NAME   "
        "(add --days N or --start YYYY-MM-DD to adjust)"
    )
    return 0


def print_templates(as_json: bool) -> int:
    """Print the template catalog as a table, or as JSON."""
    try:
        templates = list_templates()
    except TemplateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps([t.to_dict() for t in templates], indent=2))
        return 0
    if not templates:
        print("No templates are bundled.")
        return 0
    name_w = max(len(t.name) for t in templates)
    print("Scenario templates")
    for template in templates:
        print(f"  {template.name:<{name_w}}  {template.summary}")
    print()
    print(f"Copy one: {curgen_command()} new TEMPLATE [PATH]")
    return 0


def new_from_template(name: str, path: str | None, force: bool) -> int:
    """Copy a template to ``path`` (default ``NAME.yaml``) and say how to run it."""
    dest = Path(path if path is not None else f"{name}.yaml")
    try:
        written = copy_template(name, dest, force=force)
    except UnknownTemplateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except TemplateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    cmd = curgen_command()
    check = f"{cmd} run --scenario {written} --dry-run"
    run = f"{cmd} run --scenario {written} --strict"
    width = max(len(check), len(run)) + 2
    print(f"Wrote {written} from template '{name}'. Edit it, then:")
    print(f"  {check:<{width}}check that it loads")
    print(f"  {run:<{width}}run it")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point for the curgen CLI.

    Returns:
        Exit code (0 for success, non-zero for failure).
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        print(_quick_start())
        return 0

    if args.command == "presets":
        return print_presets(args.json)

    if args.command == "run":
        configure_logging(-1 if args.quiet else args.verbose)
        if args.scenario is None and args.preset is None:
            parser.error(
                "run needs a scenario: use --preset NAME (see 'curgen presets') or --scenario PATH"
            )
        if args.days is not None and not 1 <= args.days <= 365:
            parser.error(f"--days must be between 1 and 365, got {args.days}")
        try:
            jobs = resolve_jobs(args.jobs)
        except ValueError as e:
            parser.error(f"--jobs: {e}")
        if args.start is not None:
            try:
                datetime.strptime(args.start, "%Y-%m-%d")
            except ValueError:
                parser.error(f"--start must be a date like 2024-03-01, got '{args.start}'")
        scenario_path = args.scenario
        label = None
        if args.preset is not None:
            try:
                scenario_path = str(resolve_preset(args.preset))
            except PresetError as e:
                print(f"Error: {e}", file=sys.stderr)
                return 2
            label = f"{args.preset} (preset)"
        return run_simulation(
            scenario_path,
            args.output,
            fidelity=args.fidelity,
            dry_run=args.dry_run,
            seed=args.seed,
            progress=args.progress,
            strict=args.strict,
            ground_truth=args.ground_truth,
            focus=args.focus,
            focus_versions=args.focus_versions,
            focus_granularity=args.focus_granularity,
            cur_granularity=args.cur_granularity,
            split_cost_allocation=args.split_cost_allocation,
            restated_bill=args.restated_bill,
            quiet=args.quiet,
            days=args.days,
            start=args.start,
            label=label,
            cadence=args.cadence,
            jobs=jobs,
        )

    if args.command == "new":
        if args.template is None:
            if args.path is not None or args.force:
                parser.error("new: give a TEMPLATE to copy (run 'curgen new' to list them)")
            return print_templates(args.json)
        if args.json:
            parser.error("new: --json only applies when listing templates")
        return new_from_template(args.template, args.path, args.force)

    if args.command == "score":
        if not math.isfinite(args.window_hours) or args.window_hours <= 0:
            parser.error(f"--window-hours must be greater than 0, got {args.window_hours}")
        for flag, value in (
            ("--min-recall", args.min_recall),
            ("--min-precision", args.min_precision),
        ):
            if value is not None and (not math.isfinite(value) or not 0 <= value <= 1):
                parser.error(f"{flag} must be between 0 and 1, got {value}")
        return run_score(
            args.run_dir,
            args.findings_file,
            args.window_hours,
            args.json,
            args.min_recall,
            args.min_precision,
        )

    if args.command == "query":
        return run_query(args.run_output_dir, args.sql, args.sql_file)

    return 0


if __name__ == "__main__":
    sys.exit(main())
