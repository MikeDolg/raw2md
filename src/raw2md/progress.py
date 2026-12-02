"""Progress reporting: batch bar and per-file stage bar.

Each bar is two stacked lines, a label and the bar beneath it, so both bars
share a left edge and a width whatever the filename length. Engine output is
redirected during a conversion call so raw2md-engine does not corrupt the
bars. The file bar also logs its progress at DEBUG, to the log file only: on
each stage, on each new phase name, and on a heartbeat.
"""

from __future__ import annotations

import contextvars
import io
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from typing import Self, TextIO, cast

import tqdm as _tqdm_mod

from raw2md.header import DEFAULT_ENGINE

# The pipeline stages in execution order; a route runs a subset. Re-evaluation
# after inspection or post stays under the stage that just ran.
STAGE_NAMES: tuple[str, ...] = (
    "conversion",
    "cleaning",
    "quality evaluation",
    "inspection",
    "post-processing",
)

# tqdm descriptions of the engine phases, matched as substrings of a redrawn
# line, and their bracket labels.
_ENGINE_PHASES: tuple[tuple[str, str], ...] = (
    ("Detecting bboxes", "detection"),
    ("Recognizing Layout", "layout"),
    ("Running OCR Error Detection", "OCR check"),
    ("Recognizing Text", "OCR"),
    ("Recognizing tables", "tables"),
)

# Marks a tqdm progress line of an unnamed phase.
_TQDM_MARK = "%|"

# Bracket label for a recognized-but-unnamed engine progress line.
_GENERIC_PHASE = DEFAULT_ENGINE

# Fixed positions keep the lines in a stable block; file bar `row` k takes
# the two lines below row k - 1.
_BATCH_LABEL_POS = 0
_BATCH_BAR_POS = 1
_FILE_LABEL_POS = 2
_FILE_BAR_POS = 3
_FILE_ROW_LINES = 2

_LABEL_BAR_FORMAT = "{desc}:"

# A counter-only phase change redraws at most this often, in seconds.
_REDRAW_INTERVAL = 1.0

# The `n/total` of a tqdm line, before a space or a bracket; `340it` has none.
_TQDM_COUNTER = re.compile(r"\|\s*(\d+/\d+)(?=\s|\[|$)")

# A trailing counter of a phase label.
_PHASE_COUNTER = re.compile(r"\s\d+/\d+$")

# Seconds between two heartbeat records; a long engine phase emits nothing else.
_HEARTBEAT_INTERVAL = 30.0

_logger = logging.getLogger("raw2md.progress")


def _now() -> float:
    return time.monotonic()


def _format_elapsed(seconds: float) -> str:
    """`m:ss`, or `h:mm:ss` from one hour on."""
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _engine_phase_label(line: str) -> str | None:
    """Map one line of redirected engine output to a bracket label, or None.

    Another tqdm line yields the engine's name; a non-progress line None.
    """
    for needle, label in _ENGINE_PHASES:
        if needle in line:
            return label
    if _TQDM_MARK in line:
        return _GENERIC_PHASE
    return None


def _engine_phase_progress(line: str) -> str | None:
    """Like `_engine_phase_label`, plus the `n/total` of the line when it has one."""
    label = _engine_phase_label(line)
    if label is None:
        return None
    counter = _TQDM_COUNTER.search(line)
    return f"{label} {counter.group(1)}" if counter else label


def _bracket_bar_format(text: str) -> str:
    """A bar_format with `text` baked into a trailing bracket.

    tqdm's postfix always prepends ", ". The percentage reserves three columns,
    so the bar does not shift at 10% and 100%.
    """
    return "{percentage:3.0f}%|{bar}| {n_fmt}/{total_fmt} [" + text + "]"


class BatchProgress:
    """Batch-level progress bar (file count + throughput), owned by the orchestrator."""

    def __init__(self, total: int, *, file: TextIO | None = None) -> None:
        stream = file if file is not None else sys.stderr
        # leave=True would commit a finished bar at position 0, over its label.
        self._label: _tqdm_mod.tqdm[None] = _tqdm_mod.tqdm(
            total=1,
            desc="batch",
            file=stream,
            dynamic_ncols=True,
            bar_format=_LABEL_BAR_FORMAT,
            position=_BATCH_LABEL_POS,
            leave=False,
        )
        self._bar: _tqdm_mod.tqdm[None] = _tqdm_mod.tqdm(
            total=total,
            unit="file",
            file=stream,
            dynamic_ncols=True,
            bar_format=_bracket_bar_format("? files/min"),
            position=_BATCH_BAR_POS,
            leave=False,
        )

    def advance(self) -> None:
        self._bar.update(1)
        rate = self._bar.format_dict.get("rate")  # smoothed items/second, or None
        # Two decimals: a scanned book takes tens of minutes per file.
        label = f"{rate * 60:.2f} files/min" if rate else "? files/min"
        self._bar.bar_format = _bracket_bar_format(label)
        self._bar.refresh()

    def close(self) -> None:
        self._bar.close()
        self._label.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class FileProgress:
    """Per-file stage bar (names the current stage), owned by the pipeline.

    `stages` is the part of the route this bar shows, so the bar ends at
    exactly 100%. `row` 1 draws below the bar of row 0: a conversion runs
    while the main line holds another file. A daemon thread writes the
    heartbeat record until `close()`, in the logging context of the creator,
    so the record keeps the place of its file.
    """

    def __init__(
        self,
        filename: str,
        stages: Sequence[str],
        *,
        file: TextIO | None = None,
        row: int = 0,
        heartbeat_interval: float = _HEARTBEAT_INTERVAL,
    ) -> None:
        self._filename = filename
        self._seen: set[str] = set()
        # The heartbeat thread reads the stage and the phase as one pair.
        self._lock = threading.Lock()
        self._stage: str | None = None
        self._phase: str | None = None
        self._redrawn_at = 0.0
        self._started_at = _now()
        stream = file if file is not None else sys.stderr
        # leave=False: the next file reuses the same two lines.
        self._label: _tqdm_mod.tqdm[None] = _tqdm_mod.tqdm(
            total=1,
            desc=filename,
            file=stream,
            dynamic_ncols=True,
            bar_format=_LABEL_BAR_FORMAT,
            position=_FILE_LABEL_POS + row * _FILE_ROW_LINES,
            leave=False,
        )
        self._bar: _tqdm_mod.tqdm[None] = _tqdm_mod.tqdm(
            total=len(stages),
            file=stream,
            dynamic_ncols=True,
            bar_format=_bracket_bar_format(""),
            position=_FILE_BAR_POS + row * _FILE_ROW_LINES,
            leave=False,
        )
        self._stop = threading.Event()
        context = contextvars.copy_context()
        self._heartbeat = threading.Thread(
            target=context.run, args=(self._beat, heartbeat_interval), daemon=True
        )
        self._heartbeat.start()

    def update_stage(self, stage: str) -> None:
        """Label the bar with `stage`, advancing the count the first time it is seen.

        A stage may report more than once. The count never passes the total, so
        a stage outside the planned route stalls rather than overshoots.
        """
        with self._lock:
            stage_changed = stage != self._stage
            self._stage = stage
            self._phase = None
        if stage_changed:
            self._log_progress()
        self._bar.bar_format = _bracket_bar_format(stage)
        if stage in self._seen:
            self._bar.refresh()
            return
        self._seen.add(stage)
        if self._bar.n < self._bar.total:
            self._bar.update(1)
        # update() honors the redraw throttle, so a fast stage could pass unseen.
        self._bar.refresh()

    def set_phase(self, phase: str) -> None:
        """Relabel the bracket with a sub-stage phase, without advancing the count.

        A repeat of the current phase is dropped. A new phase name redraws at
        once; a change of the trailing counter alone redraws once a second.
        """
        if phase == self._phase:
            return
        name_changed = self._phase is None or _PHASE_COUNTER.sub(
            "", phase
        ) != _PHASE_COUNTER.sub("", self._phase)
        with self._lock:
            self._phase = phase
        if name_changed:
            self._log_progress()
        self._bar.bar_format = _bracket_bar_format(phase)
        now = _now()
        if name_changed or now - self._redrawn_at >= _REDRAW_INTERVAL:
            self._redrawn_at = now
            self._bar.refresh()

    def _beat(self, interval: float) -> None:
        while not self._stop.wait(interval):
            self._log_progress()

    def _log_progress(self) -> None:
        """Log `name: stage, phase, elapsed`, leaving out the unknown parts."""
        with self._lock:
            parts = [part for part in (self._stage, self._phase) if part is not None]
        parts.append(_format_elapsed(_now() - self._started_at))
        _logger.debug("%s: %s", self._filename, ", ".join(parts))

    def close(self) -> None:
        # The thread stops first: no heartbeat follows the return of close().
        self._stop.set()
        self._heartbeat.join()
        self._bar.close()
        self._label.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class _NullWriter(io.TextIOBase):
    """Write-only sink that discards output; a StringIO would hold it all."""

    def write(self, s: str) -> int:
        return len(s)

    def writable(self) -> bool:
        return True


class _PhaseSniffer(io.TextIOBase):
    """A write sink that passes output through and lifts engine phases out of it.

    Every progress line is reported with its counter; the bar drops repeats.
    The bar writes to the stderr captured at its construction, so the callback
    does not re-enter `write`.
    """

    def __init__(self, underlying: TextIO, on_phase: Callable[[str], None]) -> None:
        self._underlying = underlying
        self._on_phase = on_phase

    def write(self, s: str) -> int:
        written = self._underlying.write(s)
        # tqdm redraws with CR; one write may carry several redraws.
        for chunk in s.replace("\r", "\n").split("\n"):
            label = _engine_phase_progress(chunk)
            if label is not None:
                self._on_phase(label)
        return written

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        self._underlying.flush()


@contextmanager
def capture_engine_output(
    sink: TextIO | None = None,
    *,
    on_phase: Callable[[str], None] | None = None,
) -> Iterator[None]:
    """Redirect stdout and stderr during an engine call.

    `sink` receives the output; None discards it. `on_phase` receives each new
    engine phase. The tqdm bars hold the original stderr, so the redirect does
    not reach them.
    """
    target: TextIO = sink if sink is not None else cast(TextIO, _NullWriter())
    if on_phase is not None:
        target = cast(TextIO, _PhaseSniffer(target, on_phase))
    with redirect_stdout(target), redirect_stderr(target):
        yield
