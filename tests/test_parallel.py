"""Threaded rendering: worker-count resolution, ordered mapping, and identical output.

The CUR 2.0 and FOCUS renderers hand row chunks to worker threads
(:mod:`curgen.parallel`). The contract is that the worker count never changes a
byte of output, so the end-to-end test renders a run spanning three billing
periods, large enough to need several chunks per period, with one worker and
with four, and compares every Parquet file.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from curgen.cli import run_simulation
from curgen.cur2_files import cur2_parquet_files
from curgen.focus_files import focus_parquet_files
from curgen.parallel import (
    JOBS_ENV_VAR,
    MAX_DEFAULT_JOBS,
    available_cpus,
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

    def test_default_is_available_cpus_capped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(JOBS_ENV_VAR, raising=False)
        assert resolve_jobs() == min(available_cpus(), MAX_DEFAULT_JOBS)

    @pytest.mark.parametrize("value", [0, -2])
    def test_rejects_non_positive(self, value: int) -> None:
        with pytest.raises(ValueError, match="positive integer"):
            resolve_jobs(value)

    def test_rejects_bad_environment_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(JOBS_ENV_VAR, "many")
        with pytest.raises(ValueError, match=JOBS_ENV_VAR):
            resolve_jobs()


class TestOrderedMap:
    @pytest.mark.parametrize("jobs", [1, 4])
    def test_results_come_back_in_input_order(self, jobs: int) -> None:
        def slow_square(n: int) -> int:
            # Early items sleep longest, so completion order is reversed.
            time.sleep((20 - n) / 2000)
            return n * n

        assert list(ordered_map(slow_square, range(20), jobs)) == [n * n for n in range(20)]

    def test_one_job_runs_on_the_calling_thread(self) -> None:
        caller = threading.get_ident()
        assert set(ordered_map(lambda _: threading.get_ident(), range(5), 1)) == {caller}

    def test_input_is_consumed_lazily_and_bounded(self) -> None:
        pulled: list[int] = []

        def source() -> object:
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


def _run(output: Path, jobs: int) -> Path:
    """Run the ``startup`` preset for three billing periods; return the run directory.

    The preset starts on 2026-10-01, so 62 days runs through 2026-12-01 and
    spans 2026-10, 2026-11 and 2026-12.
    """
    code = run_simulation(
        str(resolve_preset("startup")),
        str(output),
        progress=False,
        quiet=True,
        ground_truth=False,
        focus=True,
        jobs=jobs,
        days=62,
    )
    assert code == 0
    (run_dir,) = output.iterdir()
    return run_dir


def test_worker_count_does_not_change_output(tmp_path: Path) -> None:
    """One worker and four workers write byte-identical CUR 2.0 and FOCUS files.

    The 62-day ``startup`` run spans three billing periods, and each of the
    first two bills more rows than one render chunk, so the periods are split
    across several chunks and the threaded path really runs out of order within
    and across periods.
    """
    serial = _run(tmp_path / "serial", jobs=1)
    threaded = _run(tmp_path / "threaded", jobs=4)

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
    assert serial_files, "the run wrote no Parquet files"
    for left, right in zip(serial_files, threaded_files, strict=True):
        assert left.read_bytes() == right.read_bytes(), left.relative_to(serial)
