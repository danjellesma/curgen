"""Threaded rendering: worker-count resolution, ordered mapping, and identical output.

The CUR 2.0 and FOCUS renderers hand row chunks to worker threads
(:mod:`curgen.parallel`). The contract is that the worker count never changes a
byte of output, so the end-to-end test renders a run spanning three billing
periods, several chunks each, with one worker and with six, and compares every
Parquet file.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.cli import run_simulation
from curgen.cur2_files import cur2_parquet_files
from curgen.focus_files import focus_parquet_files
from curgen.observers import cur2, focus
from curgen.parallel import (
    JOBS_ENV_VAR,
    MAX_DEFAULT_JOBS,
    ordered_map,
    resolve_jobs,
)
from curgen.presets import resolve_preset


class TestResolveJobs:
    def test_explicit_value_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(JOBS_ENV_VAR, "3")
        assert resolve_jobs(5) == 5

    def test_environment_variable_sets_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(JOBS_ENV_VAR, " 3 ")
        assert resolve_jobs() == 3

    @pytest.mark.parametrize(("cpus", "expected"), [(1, 1), (64, MAX_DEFAULT_JOBS)])
    def test_default_is_available_cpus_capped(
        self, monkeypatch: pytest.MonkeyPatch, cpus: int, expected: int
    ) -> None:
        monkeypatch.delenv(JOBS_ENV_VAR, raising=False)
        monkeypatch.setattr("curgen.parallel.available_cpus", lambda: cpus)
        assert resolve_jobs() == expected

    @pytest.mark.parametrize("value", [0, -2])
    def test_rejects_non_positive(self, value: int) -> None:
        with pytest.raises(ValueError, match="positive integer"):
            resolve_jobs(value)

    @pytest.mark.parametrize("value", ["many", "1.5"])
    def test_rejects_bad_environment_variable(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv(JOBS_ENV_VAR, value)
        with pytest.raises(ValueError, match=JOBS_ENV_VAR):
            resolve_jobs()


class TestOrderedMap:
    def test_results_come_back_in_input_order(self) -> None:
        """The first item cannot finish until a later one has, yet is still yielded first."""
        later_finished = threading.Event()

        def square(n: int) -> int:
            if n == 0:
                assert later_finished.wait(timeout=30)
            if n == 1:
                later_finished.set()
            return n * n

        assert list(ordered_map(square, range(20), 4)) == [n * n for n in range(20)]

    def test_one_job_runs_on_the_calling_thread(self) -> None:
        caller = threading.get_ident()
        assert set(ordered_map(lambda _: threading.get_ident(), range(5), 1)) == {caller}

    def test_input_is_consumed_lazily_and_bounded(self) -> None:
        pulled: list[int] = []

        def source() -> Iterator[int]:
            for n in range(100):
                pulled.append(n)
                yield n

        results = ordered_map(lambda n: n, source(), 2)
        assert next(results) == 0
        # At most jobs + 1 items are in flight ahead of the consumer.
        assert len(pulled) <= 3
        results.close()

    def test_worker_exception_propagates_in_order(self) -> None:
        def fail_on_three(n: int) -> int:
            if n == 3:
                raise RuntimeError("boom")
            return n

        results = ordered_map(fail_on_three, range(10), 4)
        assert [next(results) for _ in range(3)] == [0, 1, 2]
        with pytest.raises(RuntimeError, match="boom"):
            next(results)


#: Rows per render chunk in the end-to-end test. Small, so a short run needs many
#: chunks per billing period instead of the 65,536-row production size needing a big one.
_CHUNK_ROWS = 256


@pytest.fixture
def three_period_scenario(tmp_path: Path) -> Path:
    """The ``solo`` preset from 2026-10-31 to 2026-12-01, with a bill that carries state.

    The credit's balance runs from one billing period into the next, and tax and support
    are computed from each period's total, so periods rendered at once must still settle
    in order.
    """
    scenario = yaml.safe_load(resolve_preset("solo").read_text())
    scenario["simulation"] |= {"start_date": "2026-10-31T00:00:00", "duration_hours": 32 * 24}
    scenario["credits"] = [{"name": "promo", "amount": "200.00"}]
    scenario["tax"] = [{"tax_type": "USSalesTax", "rate": "0.08"}]
    scenario["support"] = {"plan": "business"}
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(scenario))
    return path


def _run(scenario: Path, output: Path, jobs: int) -> Path:
    """Run a scenario with CUR 2.0 and FOCUS output; return the run directory."""
    code = run_simulation(
        str(scenario),
        str(output),
        progress=False,
        quiet=True,
        ground_truth=False,
        focus=True,
        jobs=jobs,
    )
    assert code == 0
    (run_dir,) = output.iterdir()
    return run_dir


@pytest.fixture
def render_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, int]]:
    """Shrink render chunks and record ``(renderer, jobs, chunks)`` per billing period."""
    calls: list[tuple[str, int, int]] = []

    def recording(renderer: str) -> Callable[..., Iterator[Any]]:
        def wrapper(fn: Callable[[Any], Any], items: Iterable[Any], jobs: int) -> Iterator[Any]:
            chunks = 0
            for result in ordered_map(fn, items, jobs):
                chunks += 1
                yield result
            calls.append((renderer, jobs, chunks))

        return wrapper

    monkeypatch.setitem(cur2._iter_cur2_tables.__kwdefaults__, "chunk_size", _CHUNK_ROWS)
    monkeypatch.setattr(focus, "_RENDER_CHUNK_ROWS", _CHUNK_ROWS)
    monkeypatch.setattr(cur2, "ordered_map", recording("cur2"))
    monkeypatch.setattr(focus, "ordered_map", recording("focus"))
    return calls


def test_worker_count_does_not_change_output(
    tmp_path: Path, three_period_scenario: Path, render_calls: list[tuple[str, int, int]]
) -> None:
    """One worker and six workers write byte-identical CUR 2.0 and FOCUS files.

    Six workers over three billing periods is the smallest count that makes CUR 2.0
    render periods at once *and* split each into threaded chunks. The recorded calls
    prove that happened, so the comparison cannot quietly become serial against serial.
    """
    serial = _run(three_period_scenario, tmp_path / "serial", jobs=1)
    render_calls.clear()
    threaded = _run(three_period_scenario, tmp_path / "threaded", jobs=6)

    for renderer in ("cur2", "focus"):
        periods = [(jobs, chunks) for name, jobs, chunks in render_calls if name == renderer]
        assert len(periods) == 3
        assert all(jobs > 1 and chunks > 1 for jobs, chunks in periods), periods

    assert [f.parent.name for f in cur2_parquet_files(serial)] == [
        "BILLING_PERIOD=2026-10",
        "BILLING_PERIOD=2026-11",
        "BILLING_PERIOD=2026-12",
    ]
    serial_files = cur2_parquet_files(serial) + focus_parquet_files(serial)
    threaded_files = cur2_parquet_files(threaded) + focus_parquet_files(threaded)
    assert [f.relative_to(serial) for f in serial_files] == [
        f.relative_to(threaded) for f in threaded_files
    ]
    assert focus_parquet_files(serial), "the run wrote no FOCUS files"
    for left, right in zip(serial_files, threaded_files, strict=True):
        assert left.read_bytes() == right.read_bytes(), left.relative_to(serial)
