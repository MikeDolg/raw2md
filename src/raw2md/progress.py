"""Progress reporting: the progress block of a run, and engine output capture.

The block holds the batch, one engine worker after another, and the main
line, each as a label over a bar. Only the main process draws it, in place
with cursor codes, and only on a terminal; a console log line goes above it
through `console_write`. Each file also logs its progress at DEBUG, to the
log file only: on each stage, on each new phase name, and on a heartbeat.
Engine output is redirected during a conversion call so that it does not
corrupt the block.
"""

from __future__ import annotations

import contextvars
import io
import logging
import os
import re
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from typing import Self, TextIO, cast

# On Windows, importing tqdm starts colorama, which turns on the cursor codes
# of the console that the block uses.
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

# The label of the text recognition phase of the engine.
OCR_PHASE = "OCR"

# tqdm descriptions of the engine phases, matched as substrings of a redrawn
# line, and their labels.
_ENGINE_PHASES: tuple[tuple[str, str], ...] = (
    ("Detecting bboxes", "detection"),
    ("Recognizing Layout", "layout"),
    ("Running OCR Error Detection", "OCR check"),
    ("Recognizing Text", OCR_PHASE),
    ("Recognizing tables", "tables"),
)

# Marks a tqdm progress line of an unnamed phase.
_TQDM_MARK = "%|"

# Label for a recognized-but-unnamed engine progress line.
_GENERIC_PHASE = DEFAULT_ENGINE

# A counter-only phase change redraws at most this often, in seconds.
_REDRAW_INTERVAL = 1.0

# The `n/total` of a tqdm line, before a space or a bracket; `340it` has none.
_TQDM_COUNTER = re.compile(r"\|\s*(\d+/\d+)(?=\s|\[|$)")

# A trailing counter of a phase label.
_PHASE_COUNTER = re.compile(r"\s(\d+)/(\d+)$")

# Seconds between two heartbeat records; a long engine phase emits nothing else.
_HEARTBEAT_INTERVAL = 30.0

_BATCH_LABEL = "batch"
_ENGINE_LABEL = "engine {}"
_MAIN_LABEL = "llm"
_IDLE = "idle"
_ELLIPSIS = "..."
# A file name is never cut below this many characters; the line is instead.
_MIN_NAME = 8
# A bar keeps this many columns on a narrow terminal; the label after it is cut.
_MIN_BAR = 10
# The rows of the batch and the main line, two each, and of the hidden count.
_FIXED_ROWS = 5

# When neither the environment nor the stream answers (output redirected).
_FALLBACK_COLUMNS = 80
_FALLBACK_LINES = 24

# Cursor up by n lines; erase from the cursor to the end of the screen.
_CURSOR_UP = "\x1b[{}A"
_ERASE_DOWN = "\x1b[J"

_logger = logging.getLogger("raw2md.progress")


@dataclass(frozen=True)
class _Glyphs:
    """The characters of the block: the bar, its eighths, the label separator."""

    full: str
    eighths: str
    separator: str

    def bar(self, fraction: float, width: int) -> str:
        """A bar of `width` columns, filled to `fraction` of it."""
        steps = len(self.eighths) + 1
        filled, rest = divmod(int(fraction * width * steps), steps)
        bar = self.full * filled
        if rest and filled < width:
            bar += self.eighths[rest - 1]
        return bar.ljust(width)


_UNICODE_GLYPHS = _Glyphs(full="█", eighths="▏▎▍▌▋▊▉", separator="·")
_ASCII_GLYPHS = _Glyphs(full="#", eighths="", separator="-")


def _glyphs_for(stream: TextIO) -> _Glyphs:
    """The unicode glyphs, unless the encoding of `stream` cannot write them."""
    encoding = getattr(stream, "encoding", None)
    if encoding is None:
        return _UNICODE_GLYPHS
    sample = _UNICODE_GLYPHS.full + _UNICODE_GLYPHS.eighths + _UNICODE_GLYPHS.separator
    try:
        sample.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return _ASCII_GLYPHS
    return _UNICODE_GLYPHS


# The block drawn now; console lines go above it.
_drawn_block: RunProgress | None = None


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
    """Map one line of redirected engine output to a phase label, or None.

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


def phase_name(phase: str) -> str:
    """A phase label without its trailing `n/total` counter."""
    return _PHASE_COUNTER.sub("", phase)


def _phase_counter(phase: str) -> tuple[int, int] | None:
    """The trailing `n/total` of a phase label, or None."""
    match = _PHASE_COUNTER.search(phase)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def terminal_size(stream: TextIO) -> tuple[int, int]:
    """Columns and lines of the terminal of `stream`.

    `COLUMNS` and `LINES` win. `shutil.get_terminal_size()` always asks
    stdout, while the console and the block write to stderr, which may be the
    only terminal.
    """
    try:
        measured: os.terminal_size | None = os.get_terminal_size(stream.fileno())
    except (AttributeError, ValueError, OSError):
        measured = None
    return (
        _dimension("COLUMNS", measured.columns if measured else 0, _FALLBACK_COLUMNS),
        _dimension("LINES", measured.lines if measured else 0, _FALLBACK_LINES),
    )


def _dimension(variable: str, measured: int, fallback: int) -> int:
    try:
        value = int(os.environ[variable])
    except (KeyError, ValueError):
        value = 0
    if value > 0:
        return value
    return measured or fallback


def console_write(lines: Sequence[str], stream: TextIO) -> None:
    """Write whole console lines, above the block when one is drawn on `stream`.

    Elsewhere `tqdm.write` keeps a live tqdm bar, such as that of a download,
    intact, provided that each line is one terminal row.
    """
    block = _drawn_block
    if block is not None and block.stream is stream and block.write_lines(lines):
        return
    for line in lines:
        _tqdm_mod.tqdm.write(line, file=stream)


def _is_terminal(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    return bool(isatty is not None and isatty())


@dataclass(frozen=True)
class _FileState:
    """What the block draws of a file; `done` counts the planned stages begun."""

    stage: str | None
    phase: str | None
    done: int
    total: int


class FileProgress:
    """One file in the block: its stage, its phase, its heartbeat.

    `stages` are the stages that the bar of the file counts; a stage counts
    once, when it begins, so the last one fills the bar. A daemon thread
    writes the heartbeat record until `close()`, in the logging context of
    the creator, so the record keeps the place of its file. `on_change`
    redraws the block; `on_close` frees the place of the file.
    """

    def __init__(
        self,
        filename: str,
        on_change: Callable[[], None],
        on_close: Callable[[FileProgress], None],
        *,
        stages: Sequence[str] = (),
        heartbeat_interval: float = _HEARTBEAT_INTERVAL,
    ) -> None:
        self.filename = filename
        self._on_change = on_change
        self._on_close = on_close
        self._stages = tuple(stages)
        self._begun: set[str] = set()
        # The heartbeat and the block read the stage and the phase as one pair.
        self._lock = threading.Lock()
        self._stage: str | None = None
        self._phase: str | None = None
        self._redrawn_at = 0.0
        self._started_at = _now()
        self._stop = threading.Event()
        context = contextvars.copy_context()
        self._heartbeat = threading.Thread(
            target=context.run, args=(self._beat, heartbeat_interval), daemon=True
        )
        self._heartbeat.start()

    def state(self) -> tuple[str | None, str | None]:
        """The stage and the phase, each None before it is known."""
        with self._lock:
            return self._stage, self._phase

    def snapshot(self) -> _FileState:
        """The stage, the phase, and the bar count, read together."""
        with self._lock:
            return _FileState(
                self._stage, self._phase, len(self._begun), len(self._stages)
            )

    def update_stage(self, stage: str) -> None:
        """Show `stage`; a new stage drops the phase of the previous one."""
        with self._lock:
            stage_changed = stage != self._stage
            self._stage = stage
            self._phase = None
            if stage in self._stages:
                self._begun.add(stage)
        if stage_changed:
            self._log_progress()
        self._on_change()

    def set_phase(self, phase: str) -> None:
        """Show a sub-stage phase.

        A repeat of the current phase is dropped. A new phase name redraws at
        once; a change of the trailing counter alone redraws once a second.
        """
        with self._lock:
            if phase == self._phase:
                return
            name_changed = self._phase is None or phase_name(phase) != phase_name(
                self._phase
            )
            self._phase = phase
            now = _now()
            redraw = name_changed or now - self._redrawn_at >= _REDRAW_INTERVAL
            if redraw:
                self._redrawn_at = now
        if name_changed:
            self._log_progress()
        if redraw:
            self._on_change()

    def _beat(self, interval: float) -> None:
        while not self._stop.wait(interval):
            self._log_progress()

    def _log_progress(self) -> None:
        """Log `name: stage, phase, elapsed`, leaving out the unknown parts."""
        stage, phase = self.state()
        parts = [part for part in (stage, phase) if part is not None]
        parts.append(_format_elapsed(_now() - self._started_at))
        _logger.debug("%s: %s", self.filename, ", ".join(parts))

    def close(self) -> None:
        # The thread stops first: no heartbeat follows the return of close().
        self._stop.set()
        self._heartbeat.join()
        self._on_close(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class RunProgress:
    """The progress block of a run: the batch, the engine workers, the main line.

    Each is a label over a bar `NN%|bar| n/total [text]`. The batch counts
    files; an engine worker counts the phase of its conversion; the main line
    counts the stages of its file after the conversion. A participant
    without a file is its label with `idle`. When the block does not fit the
    terminal height, the last engine workers give way to a line that counts
    them. Off a terminal nothing is drawn, and the files still log their
    progress. Every method is thread-safe.
    """

    def __init__(
        self,
        total: int,
        *,
        workers: int = 1,
        file: TextIO | None = None,
        heartbeat_interval: float = _HEARTBEAT_INTERVAL,
    ) -> None:
        global _drawn_block  # noqa: PLW0603 -- one block per process, which the console handler finds
        self.stream = file if file is not None else sys.stderr
        self._total = total
        self._done = 0
        self._started_at = _now()
        self._heartbeat_interval = heartbeat_interval
        self._lock = threading.RLock()
        self._engines: list[FileProgress | None] = [None] * workers
        self._main: FileProgress | None = None
        self._drawn = 0
        self._glyphs = _glyphs_for(self.stream)
        self._draws = _is_terminal(self.stream)
        if self._draws:
            _drawn_block = self
            self.refresh()

    def advance(self) -> None:
        """Count one more finished file."""
        with self._lock:
            self._done += 1
        self.refresh()

    def engine_file(self, filename: str) -> FileProgress:
        """Show a conversion in the first free engine place until its `close`."""
        progress = self._file(filename, ())
        with self._lock:
            try:
                slot = self._engines.index(None)
            except ValueError:
                slot = len(self._engines)
                self._engines.append(None)
            self._engines[slot] = progress
        progress.update_stage(STAGE_NAMES[0])  # conversion
        return progress

    def main_file(self, filename: str, stages: Sequence[str]) -> FileProgress:
        """Show the file of the main line until its `close`; its bar counts `stages`."""
        progress = self._file(filename, stages)
        with self._lock:
            self._main = progress
        self.refresh()
        return progress

    def _file(self, filename: str, stages: Sequence[str]) -> FileProgress:
        return FileProgress(
            filename,
            self.refresh,
            self._release,
            stages=stages,
            heartbeat_interval=self._heartbeat_interval,
        )

    def _release(self, progress: FileProgress) -> None:
        with self._lock:
            if self._main is progress:
                self._main = None
            self._engines = [None if f is progress else f for f in self._engines]
        self.refresh()

    def refresh(self) -> None:
        """Redraw the block."""
        self.write_lines(())

    def write_lines(self, lines: Sequence[str]) -> bool:
        """Write whole lines above the block and redraw it; False when not drawn."""
        with self._lock:
            if not self._draws:
                return False
            columns, height = terminal_size(self.stream)
            block = self._render(columns, height)
            above = "".join(f"{line}\n" for line in lines)
            self._write(self._erase() + above + "\n".join(block))
            self._drawn = len(block)
            return self._draws

    def close(self) -> None:
        """Erase the block; the lines after it start where it started."""
        global _drawn_block  # noqa: PLW0603 -- see __init__
        with self._lock:
            if not self._draws:
                return
            self._write(self._erase())
            self._drawn = 0
            self._draws = False
        if _drawn_block is self:
            _drawn_block = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _erase(self) -> str:
        """Move to the first line of the block and erase down from there."""
        if self._drawn == 0:
            return ""
        up = _CURSOR_UP.format(self._drawn - 1) if self._drawn > 1 else ""
        return "\r" + up + _ERASE_DOWN

    def _write(self, text: str) -> None:
        try:
            self.stream.write(text)
            self.stream.flush()
        except (OSError, ValueError):
            # A broken console turns the block off; the file it shows goes on.
            self._draws = False

    def _render(self, columns: int, height: int) -> list[str]:
        """The lines of the block; one terminal line is left for the cursor.

        No lines when even the fixed rows do not fit the height.
        The fit counts two rows for every participant, idle or not, so the
        number of hidden workers does not change as files come and go.
        """
        engines = list(enumerate(self._engines, 1))
        room = height - 1
        hidden = 0
        if 2 * (len(engines) + 2) > room:
            shown = (room - _FIXED_ROWS) // 2
            if shown < 0:
                # A block taller than the terminal scrolls its top row away,
                # and the next redraw could not erase it.
                return []
            hidden = len(engines) - shown
            engines = engines[:shown]
        lines = [
            _clip(f"{_BATCH_LABEL}:", columns),
            self._bar(self._done, self._total, self._rate(), columns),
        ]
        for number, progress in engines:
            lines.extend(
                self._participant(
                    _ENGINE_LABEL.format(number), progress, columns, engine=True
                )
            )
        lines.extend(self._participant(_MAIN_LABEL, self._main, columns, engine=False))
        if hidden:
            lines.append(_clip(f"{_ELLIPSIS} {hidden} more engine workers", columns))
        return lines

    def _rate(self) -> str:
        elapsed = _now() - self._started_at
        # Two decimals: a scanned book takes tens of minutes per file.
        if self._done and elapsed > 0:
            return f"{self._done / elapsed * 60:.2f} files/min"
        return "? files/min"

    def _participant(
        self,
        label: str,
        progress: FileProgress | None,
        columns: int,
        *,
        engine: bool,
    ) -> list[str]:
        """The label and the bar of a participant, or its label with `idle`.

        The main line counts its planned stages and shows the stage with its
        phase. An engine worker counts the `n/total` of its phase, or shows
        `0/1` with the phase, or with the stage before the first phase.
        """
        if progress is None:
            return [_clip(f"{label}: {_IDLE}", columns)]
        state = progress.snapshot()
        head = _name_label(
            f"{label} {self._glyphs.separator} ", progress.filename, columns
        )
        if engine:
            text = state.phase or state.stage or ""
            counter = _phase_counter(text)
            if counter is None:
                return [head, self._bar(0, 1, text, columns)]
            return [head, self._bar(*counter, phase_name(text), columns)]
        text = ", ".join(part for part in (state.stage, state.phase) if part)
        return [head, self._bar(state.done, state.total, text, columns)]

    def _bar(self, done: int, total: int, text: str, columns: int) -> str:
        """`NN%|bar| done/total [text]`; the bar takes the columns left over."""
        fraction = min(done / total, 1.0) if total > 0 else 0.0
        percent = min(done * 100 // total, 100) if total > 0 else 0
        left = f"{percent:3d}%|"
        right = f"| {done}/{total}" + (f" [{text}]" if text else "")
        width = max(columns - 1 - _cells(left) - _cells(right), _MIN_BAR)
        return _clip(left + self._glyphs.bar(fraction, width) + right, columns)


def _name_label(prefix: str, name: str, columns: int) -> str:
    """`prefix` and the file name with a colon; a long name gives way first."""
    room = max(columns - 1 - _cells(prefix) - 1, _MIN_NAME)
    if _cells(name) > room:
        name = _cut(name, room - len(_ELLIPSIS)) + _ELLIPSIS
    return _clip(f"{prefix}{name}:", columns)


def _clip(line: str, columns: int) -> str:
    """Keep a line off the last column: a wrapped line breaks the cursor moves."""
    return _cut(line, max(columns - 1, 1))


def _char_cells(char: str) -> int:
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def _cells(text: str) -> int:
    """Terminal columns the text takes: a wide character takes two."""
    return sum(_char_cells(char) for char in text)


def _cut(text: str, cells: int) -> str:
    """The longest prefix of `text` that fits in `cells` columns."""
    used = 0
    for index, char in enumerate(text):
        used += _char_cells(char)
        if used > cells:
            return text[:index]
    return text


class _NullWriter(io.TextIOBase):
    """Write-only sink that discards output; a StringIO would hold it all."""

    def write(self, s: str) -> int:
        return len(s)

    def writable(self) -> bool:
        return True


class _PhaseSniffer(io.TextIOBase):
    """A write sink that passes output through and lifts engine phases out of it.

    Every progress line is reported with its counter; `FileProgress` drops
    repeats. The block writes to the stderr captured at its construction, so
    the callback does not re-enter `write`.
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
    engine phase. The block holds the original stderr, so the redirect does not
    reach it.
    """
    target: TextIO = sink if sink is not None else cast(TextIO, _NullWriter())
    if on_phase is not None:
        target = cast(TextIO, _PhaseSniffer(target, on_phase))
    with redirect_stdout(target), redirect_stderr(target):
        yield
