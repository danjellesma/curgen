"""Worker-count resolution and an order-preserving thread map for the renderers.

Rendering a billing period is a pipeline: the hourly expansion yields blocks of
rows, each block is cut into fixed-size chunks, each chunk becomes a pyarrow
table, and the tables stream into one Parquet file. Turning a chunk into a table
is a pure function of the chunk and of state built once per run, and most of its
time is spent inside Polars and pyarrow kernels, which release the GIL. So
several chunks can render on threads at once while the calling thread keeps
expanding and writing, with no pickling and no change to the output:
:func:`ordered_map` returns results in input order, so the file receives the
same tables in the same order as a serial run.

Threads rather than processes, because the inputs are large Polars frames and
Arrow arrays that a process pool would have to serialize, and because Polars'
thread pool does not survive ``fork``.
"""

from __future__ import annotations

import os
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

__all__ = ["JOBS_ENV_VAR", "MAX_DEFAULT_JOBS", "available_cpus", "ordered_map", "resolve_jobs"]

#: Environment variable that sets the default worker count when ``--jobs`` is not given.
JOBS_ENV_VAR = "CURGEN_JOBS"

#: Most worker threads chosen automatically. Each Parquet file is still encoded by
#: one thread, which becomes the bottleneck at about three workers, and every
#: in-flight chunk holds its rendered rows (roughly 120 MB for a 65,536-row CUR 2.0
#: chunk), so more workers add memory without adding speed.
MAX_DEFAULT_JOBS = 4


def available_cpus() -> int:
    """CPUs this process may run on.

    Honours CPU affinity (``taskset``, container CPU sets) where the platform
    exposes it, and falls back to the machine's CPU count elsewhere.

    Returns:
        At least 1.
    """
    if hasattr(os, "sched_getaffinity"):
        return max(1, len(os.sched_getaffinity(0)))
    return max(1, os.cpu_count() or 1)


def resolve_jobs(jobs: int | None = None) -> int:
    """Resolve a requested worker count.

    Args:
        jobs: An explicit count, or ``None`` for the default: the
            :data:`JOBS_ENV_VAR` environment variable if set, otherwise the
            available CPUs capped at :data:`MAX_DEFAULT_JOBS`.

    Returns:
        A worker count of at least 1. ``1`` means render on the calling thread.

    Raises:
        ValueError: If ``jobs`` or the environment variable is not a positive
            integer.
    """
    if jobs is None:
        raw = os.environ.get(JOBS_ENV_VAR, "").strip()
        if not raw:
            return min(available_cpus(), MAX_DEFAULT_JOBS)
        try:
            jobs = int(raw)
        except ValueError:
            raise ValueError(f"{JOBS_ENV_VAR} must be a positive integer, got {raw!r}") from None
    if jobs < 1:
        raise ValueError(f"worker count must be a positive integer, got {jobs}")
    return jobs


def ordered_map[T, R](fn: Callable[[T], R], items: Iterable[T], jobs: int) -> Iterator[R]:
    """Apply ``fn`` to ``items`` on up to ``jobs`` threads, yielding results in input order.

    ``items`` is consumed lazily on the calling thread, at most ``jobs + 1``
    items ahead of the result being yielded: enough to keep every worker busy
    while the caller handles one result, and no more, because each finished
    result waiting to be consumed holds memory. With ``jobs == 1`` no thread is started and this is a
    plain lazy ``map``.

    ``fn`` must be safe to run concurrently with itself and with whatever the
    caller does between pulls; it should not touch shared mutable state.

    Args:
        fn: The function to apply.
        items: The inputs, in order.
        jobs: Worker threads; see :func:`resolve_jobs`.

    Yields:
        ``fn(item)`` for each item, in input order. An exception raised by
        ``fn`` propagates when its result would have been yielded.
    """
    if jobs <= 1:
        for item in items:
            yield fn(item)
        return
    window = jobs + 1
    pending: deque[Future[R]] = deque()
    with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="curgen-render") as pool:
        try:
            for item in items:
                pending.append(pool.submit(fn, item))
                if len(pending) >= window:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
        finally:
            # A consumer that stops early, or an error, must not leave queued
            # work running: cancel what has not started, then let the
            # executor's exit wait for the rest.
            for future in pending:
                future.cancel()
