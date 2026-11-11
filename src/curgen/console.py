"""Terminal output helpers for the ``curgen`` CLI: formatting and live progress.

No third-party dependencies. Colour is only used on a TTY and is disabled by the
``NO_COLOR`` environment variable (https://no-color.org).
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, TextIO

if TYPE_CHECKING:
    from collections.abc import Callable

ProgressMode = Literal["live", "plain", "off"]

_CLEAR_EOL = "\x1b[K"


def color_enabled(stream: TextIO | None = None) -> bool:
    """Whether to emit ANSI colour on ``stream`` (a TTY, and ``NO_COLOR`` unset)."""
    stream = stream or sys.stdout
    return stream.isatty() and not os.environ.get("NO_COLOR")


def style(text: str, code: str, enabled: bool) -> str:
    """Wrap ``text`` in an ANSI SGR ``code`` when ``enabled``."""
    return f"\x1b[{code}m{text}\x1b[0m" if enabled else text


def fmt_duration(seconds: float) -> str:
    """``0:07``, ``12:03`` or ``1:02:03`` style clock for a number of seconds."""
    total = max(0, round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def fmt_wall(seconds: float) -> str:
    """Compact human duration for the summary: ``0.8s``, ``42s``, ``3m 07s``."""
    if seconds < 10:
        return f"{seconds:.1f}s"
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes}m {secs:02d}s"


def fmt_bytes(size: float) -> str:
    """``12.3 MB`` style size."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"  # pragma: no cover


def fmt_money(amount: float) -> str:
    """``$1,234`` for amounts of $100 or more, ``$12.34`` for smaller ones."""
    return f"${amount:,.0f}" if abs(amount) >= 100 else f"${amount:,.2f}"


def curgen_command() -> str:
    """How the user invoked the CLI, for commands we print for them to paste.

    ``uv run`` puts the console script on ``PATH`` only for its own child process, so a
    bare ``curgen`` printed from there would fail in the user's shell.
    """
    return "uv run curgen" if os.environ.get("UV_RUN_RECURSION_DEPTH") else "curgen"


def fmt_count(n: int) -> str:
    """Thousands-separated integer."""
    return f"{n:,}"


class ProgressReporter:
    """Hour-tick progress display.

    ``live`` redraws one in-place ``\\r`` line (throttled); ``plain`` prints a few
    milestone lines; ``off`` prints nothing but still records phase timings, which the
    final summary needs.

    Phase timings: *setup* ends at the first tick, *simulate* ends at the last tick,
    and *write* (closing billing intervals and finalising the Parquet/JSONL files) is
    whatever follows until :meth:`finish`.
    """

    MILESTONES = (25, 50, 75)

    def __init__(
        self,
        mode: ProgressMode,
        start_date: datetime,
        resource_count: Callable[[], int],
        stream: TextIO | None = None,
        clock: Callable[[], float] = time.monotonic,
        min_interval: float = 0.1,
    ) -> None:
        self.mode = mode
        self.start_date = start_date
        self.resource_count = resource_count
        self.stream = stream or sys.stdout
        self._clock = clock
        self._min_interval = min_interval
        self._color = color_enabled(self.stream)
        self.t_begin = clock()
        self.t_first_tick: float | None = None
        self.t_last_tick: float | None = None
        self.t_end: float | None = None
        self._last_draw = float("-inf")
        self._next_milestone = 0
        self._drew_live = False

    # -- callback wired into FluxDirector.progress_callback --------------------
    def __call__(self, hour: int, total: int) -> None:
        now = self._clock()
        if self.t_first_tick is None:
            self.t_first_tick = now
        self.t_last_tick = now
        last = hour >= total - 1
        if self.mode == "live":
            if last or now - self._last_draw >= self._min_interval:
                self._last_draw = now
                self._draw_live(hour + 1, total, now)
            if last:
                self._write_live(self._pad("Writing output files (this can take a while)..."))
        elif self.mode == "plain":
            pct = (hour + 1) * 100 // total
            while (
                self._next_milestone < len(self.MILESTONES)
                and pct >= self.MILESTONES[self._next_milestone]
            ):
                self._plain_line(hour + 1, total, now)
                self._next_milestone += 1
            if last:
                self.stream.write("Writing output files (this can take a while)...\n")
                self.stream.flush()

    def finish(self) -> None:
        """Mark the end of the write phase and release the live line."""
        self.t_end = self._clock()
        if self.mode == "live" and self._drew_live:
            self._write_live(self._pad(""))
            self.stream.write("\r")
            self.stream.flush()

    # -- phase timings ---------------------------------------------------------
    def phases(self) -> tuple[float, float, float]:
        """``(setup, simulate, write)`` seconds."""
        end = self.t_end if self.t_end is not None else self._clock()
        first = self.t_first_tick if self.t_first_tick is not None else end
        last = self.t_last_tick if self.t_last_tick is not None else end
        return first - self.t_begin, max(0.0, last - first), max(0.0, end - last)

    # -- drawing ---------------------------------------------------------------
    def _sim_clock(self, done: int) -> str:
        moment = self.start_date + timedelta(hours=max(0, done - 1))
        return f"day {(done - 1) // 24 + 1} {moment:%H}:00"

    def _eta(self, done: int, total: int, now: float) -> str:
        first = self.t_first_tick if self.t_first_tick is not None else now
        elapsed = now - first
        if done < 2 or elapsed <= 0:
            return "--:--"
        return fmt_duration(elapsed * (total - done) / done)

    def _plain_line(self, done: int, total: int, now: float) -> None:
        line = (
            f"  {done * 100 // total:>3d}%  {self._sim_clock(done)}  "
            f"{fmt_count(self.resource_count())} resources  "
            f"elapsed {fmt_duration(now - self.t_begin)}"
        )
        self.stream.write(line + "\n")
        self.stream.flush()

    def _draw_live(self, done: int, total: int, now: float) -> None:
        frac = done / total
        width = 24
        filled = round(width * frac)
        fill, empty = ("#", "-") if _ascii_only(self.stream) else ("█", "░")
        bar = fill * filled + empty * (width - filled)
        bar = style(bar, "36", self._color)
        text = (
            f"[{bar}] {frac * 100:3.0f}%  {self._sim_clock(done)}  "
            f"{fmt_count(self.resource_count())} resources  "
            f"{fmt_duration(now - self.t_begin)} elapsed  ETA {self._eta(done, total, now)}"
        )
        self._write_live(self._fit(text))

    def _fit(self, text: str) -> str:
        # ANSI codes do not take columns; measure the visible text only.
        visible = _strip_ansi(text)
        cols = shutil.get_terminal_size((100, 20)).columns - 1
        if len(visible) > cols:
            # Drop the trailing ETA/elapsed fields rather than wrapping (a wrap would scroll).
            text = text[: len(text) - (len(visible) - cols)]
        return text

    def _pad(self, text: str) -> str:
        return text

    def _write_live(self, text: str) -> None:
        self._drew_live = True
        self.stream.write("\r" + text + _CLEAR_EOL)
        self.stream.flush()


def _strip_ansi(text: str) -> str:
    out: list[str] = []
    skipping = False
    for ch in text:
        if ch == "\x1b":
            skipping = True
        elif skipping:
            if ch == "m":
                skipping = False
        else:
            out.append(ch)
    return "".join(out)


def _ascii_only(stream: TextIO) -> bool:
    encoding = (getattr(stream, "encoding", None) or "").lower()
    return "utf" not in encoding
