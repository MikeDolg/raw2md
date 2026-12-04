"""Logging configuration for raw2md.

The console shows WARNING and above plus the INFO records flagged by
`screen_info` (the run start and the summary); other INFO stays in the file.
The file handler logs DEBUG to ~/.raw2md/logs/raw2md.log. It opens after the
run lock; the previous log moves to logs/old/ first. Raw engine output stays
out of the log, where it would bury the records; only the last lines of a
worker that died reach it.

The console wraps each record to the terminal width, colors it on a tty
(honoring NO_COLOR), and drops tracebacks, which go to the file only. The
records of raw2md go through the "raw2md" logger. The warnings of Python
and the WARNING records of other libraries reach the root logger, whose
console handler shows them above the progress block too. A record about a
queued file starts with its place in the queue, `[i/N]`, whichever thread
or process wrote it.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
import textwrap
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, TextIO

from raw2md.paths import logs_dir
from raw2md.progress import console_write, terminal_size

_LOG_FILENAME = "raw2md.log"
_OLD_DIRNAME = "old"
_STAMP_FORMAT = "%Y%m%d-%H%M%S"
_OLD_LOG_PATTERN = re.compile(
    r"^raw2md-(?P<stamp>\d{8}-\d{6})(?:-(?P<number>\d+))?\.log$"
)
# Records held before the lock; a run logs far fewer.
_BUFFER_CAPACITY = 100_000
_CONSOLE_FORMAT = "%(levelname)s: %(file_place)s%(message)s"
_FILE_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(file_place)s%(message)s"

# LogRecord attribute that marks an INFO record for the console.
_SCREEN_ATTR = "screen"

# LogRecord attribute with the `[i/N] ` prefix of the file, or "".
_PLACE_ATTR = "file_place"

# The place in the queue of the file this context works on: `(index, total)`.
_file_place: ContextVar[tuple[int, int] | None] = ContextVar(
    "raw2md_file_place", default=None
)

_WRAP_INDENT = "  "

# Checked high to low: a level takes the first threshold it clears.
_LEVEL_COLORS: tuple[tuple[int, str], ...] = (
    (logging.ERROR, "\x1b[31m"),  # red
    (logging.WARNING, "\x1b[33m"),  # yellow
    (logging.INFO, "\x1b[36m"),  # cyan
)
_COLOR_RESET = "\x1b[0m"


class _ConsoleFormatter(logging.Formatter):
    """Formats without the exception traceback, even when `exc_info` is set.

    Handlers share one `LogRecord`, so `exc_info` and `exc_text` are restored
    for the file handler that runs next.
    """

    def format(self, record: logging.LogRecord) -> str:
        exc_info, record.exc_info = record.exc_info, None
        exc_text, record.exc_text = record.exc_text, None
        try:
            return super().format(record)
        finally:
            record.exc_info = exc_info
            record.exc_text = exc_text


def _level_color(levelno: int) -> str | None:
    for threshold, color in _LEVEL_COLORS:
        if levelno >= threshold:
            return color
    return None


def screen_info(logger: logging.Logger, msg: str, *args: object) -> None:
    """Log an INFO record that also reaches the console."""
    logger.info(msg, *args, extra={_SCREEN_ATTR: True})


@contextmanager
def file_place(index: int, total: int) -> Iterator[None]:
    """Prefix each record of this context with `[index/total]`.

    A new thread starts without the place; a thread that works for a file
    enters the place itself.
    """
    token = _file_place.set((index, total))
    try:
        yield
    finally:
        _file_place.reset(token)


# The `extra` of a record about the whole run, logged while a file is in hand.
RUN_RECORD: Mapping[str, str] = MappingProxyType({_PLACE_ATTR: ""})


class FilePlaceFilter(logging.Filter):
    """Stamps the `[i/N] ` prefix of the current file on a record, once.

    It runs in the thread that emits the record, so a record that waits in the
    buffer keeps the place it was written under.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, _PLACE_ATTR):
            place = _file_place.get()
            prefix = f"[{place[0]}/{place[1]}] " if place is not None else ""
            setattr(record, _PLACE_ATTR, prefix)
        return True


class _ConsoleFilter(logging.Filter):
    """Admits WARNING and above, plus INFO flagged via `screen_info`."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or getattr(record, _SCREEN_ATTR, False)


def _console_width(stream: TextIO) -> int:
    """Terminal width for `stream`, the one the console handler writes to."""
    return terminal_size(stream)[0]


def _wrap_console_message(message: str, width: int) -> list[str]:
    """Word-wrap `message` so every returned line fits in `width` columns.

    Each entry is one physical line: the progress block and a tqdm bar redraw
    assuming that one line takes one terminal row.
    """
    lines: list[str] = []
    for paragraph in message.split("\n"):
        wrapped = textwrap.wrap(
            paragraph,
            width=width,
            subsequent_indent=_WRAP_INDENT,
            break_long_words=True,
            break_on_hyphens=False,
        )
        lines.extend(wrapped or [""])
    return lines


# The generic base is for mypy only; the runtime base stays unparameterized.
if TYPE_CHECKING:
    _StreamHandlerBase = logging.StreamHandler[TextIO]
else:
    _StreamHandlerBase = logging.StreamHandler


class _TqdmStreamHandler(_StreamHandlerBase):
    """Console handler that writes through `console_write`, not the raw stream.

    A direct write races the redraw of the progress block or of a tqdm bar and
    clips the message (`WARNING` becomes `ARNING`). Both stay intact only when
    each line is one terminal row, so records are wrapped to the width first.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            color = self._color_for(record.levelno)
            lines = _wrap_console_message(msg, _console_width(self.stream))
            if color is not None:
                lines = [f"{color}{line}{_COLOR_RESET}" for line in lines]
            console_write(lines, self.stream)
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 -- Handler.emit must not raise
            self.handleError(record)

    def _color_for(self, levelno: int) -> str | None:
        """The ANSI color for `levelno`; None off a tty or under NO_COLOR."""
        isatty = getattr(self.stream, "isatty", None)
        if isatty is None or not isatty() or "NO_COLOR" in os.environ:
            return None
        return _level_color(levelno)


class _LibraryConsoleHandler(_TqdmStreamHandler):
    """The console handler of the root logger: warnings and other libraries.

    Without a handler of its own, the root logger prints through
    `logging.lastResort` straight to stderr, across the progress block.
    """


class _LogBuffer(logging.handlers.MemoryHandler):
    """Holds records until the run lock is taken and the log file exists."""

    def __init__(self) -> None:
        # No target and a flush level above CRITICAL: nothing leaves the buffer
        # before `attach_log_file`.
        super().__init__(_BUFFER_CAPACITY, flushLevel=logging.CRITICAL + 1)
        self.setLevel(logging.DEBUG)


def setup_logging(log_file: bool) -> TextIO | None:
    """Configure the raw2md logger; `log_file` buffers records for the file.

    The file opens only in `attach_log_file`, after the run lock: a run that
    the lock refuses must not touch the log of the live run.

    Always returns None: engine output is not written to the log. The return
    type keeps room for an engine output sink.
    """
    logger = logging.getLogger("raw2md")
    logger.setLevel(logging.DEBUG)
    # A repeated call (resume, tests) replaces the handlers.
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = False

    console = _TqdmStreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    console.addFilter(FilePlaceFilter())
    console.addFilter(_ConsoleFilter())
    console.setFormatter(_ConsoleFormatter(_CONSOLE_FORMAT))
    logger.addHandler(console)

    if log_file:
        buffer = _LogBuffer()
        buffer.addFilter(FilePlaceFilter())
        logger.addHandler(buffer)
    _show_library_warnings()
    return None


def release_library_warnings() -> None:
    """Undo `setup_logging` for the warnings: a caller of `run` keeps its own."""
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if isinstance(handler, _LibraryConsoleHandler):
            handler.close()
            root.removeHandler(handler)
    logging.captureWarnings(False)


def _show_library_warnings() -> None:
    """Route the warnings of Python and of other libraries to the console."""
    release_library_warnings()
    root = logging.getLogger()
    console = _LibraryConsoleHandler(sys.stderr)
    console.setLevel(logging.WARNING)
    console.addFilter(FilePlaceFilter())
    console.setFormatter(_ConsoleFormatter(_CONSOLE_FORMAT))
    root.addHandler(console)
    logging.captureWarnings(True)


def _log_buffer(logger: logging.Logger) -> _LogBuffer | None:
    for handler in logger.handlers:
        if isinstance(handler, _LogBuffer):
            return handler
    return None


def drop_log_buffer() -> None:
    """Discard the buffered records of a run that never got the lock."""
    logger = logging.getLogger("raw2md")
    buffer = _log_buffer(logger)
    if buffer is not None:
        logger.removeHandler(buffer)
        buffer.close()


def close_log_file() -> None:
    """Close the log file, so the next run can move it once the lock is free.

    Windows refuses to rename a file that another process holds open.
    """
    logger = logging.getLogger("raw2md")
    for handler in logger.handlers[:]:
        if isinstance(handler, logging.FileHandler):
            logger.removeHandler(handler)
            handler.close()


def attach_log_file(keep: int) -> None:
    """Open `raw2md.log`, move the past log to `logs/old/`, and flush the buffer.

    `keep` is the number of past logs left in `logs/old/`; 0 overwrites the
    past log. A failed move or delete is a warning, and the log is rewritten.
    No-op when the run has no file logging.
    """
    logger = logging.getLogger("raw2md")
    buffer = _log_buffer(logger)
    if buffer is None:
        return
    log_dir: Path = logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / _LOG_FILENAME
    warnings = _rotate_logs(log_dir, log_path, keep)

    # FileHandler closes its file on close(), so reconfiguring leaks nothing.
    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.addFilter(FilePlaceFilter())
    file_handler.setFormatter(logging.Formatter(_FILE_FORMAT))
    logger.addHandler(file_handler)
    buffer.setTarget(file_handler)
    buffer.flush()
    logger.removeHandler(buffer)
    buffer.close()
    for message in warnings:
        logger.warning("%s", message)


def _rotate_logs(log_dir: Path, log_path: Path, keep: int) -> list[str]:
    """Move the past log into `logs/old/` and prune it; return the warnings."""
    old_dir = log_dir / _OLD_DIRNAME
    warnings: list[str] = []
    if keep > 0 and log_path.is_file():
        try:
            _move_past_log(log_path, old_dir)
        except OSError as error:
            warnings.append(f"could not move the past log {log_path}: {error}")
    warnings.extend(_prune_old_logs(old_dir, keep))
    return warnings


def _move_past_log(log_path: Path, old_dir: Path) -> None:
    # Local time, as the console banner shows it.
    modified = datetime.fromtimestamp(log_path.stat().st_mtime, tz=UTC)
    stamp = modified.astimezone().strftime(_STAMP_FORMAT)
    old_dir.mkdir(exist_ok=True)
    # A number above every survivor of the second: pruning may have freed the
    # plain name while a `-N` file stays, and a reused name would sort oldest.
    taken = [
        int(match["number"] or 1)
        for entry in old_dir.iterdir()
        if (match := _OLD_LOG_PATTERN.match(entry.name)) and match["stamp"] == stamp
    ]
    number = max(taken, default=0) + 1
    name = f"raw2md-{stamp}.log" if number == 1 else f"raw2md-{stamp}-{number}.log"
    log_path.replace(old_dir / name)


def _prune_old_logs(old_dir: Path, keep: int) -> list[str]:
    """Delete the oldest past logs beyond `keep`; other files stay."""
    try:
        names = [entry.name for entry in old_dir.iterdir()]
    except FileNotFoundError:
        return []
    except OSError as error:
        return [f"could not list {old_dir}: {error}"]
    found: list[tuple[str, int, str]] = []
    for name in names:
        match = _OLD_LOG_PATTERN.match(name)
        if match is not None:
            # No suffix sorts as the first of its second, `-2` as the second.
            found.append((match["stamp"], int(match["number"] or 1), name))
    found.sort()
    warnings: list[str] = []
    for _, _, name in found[: max(len(found) - keep, 0)]:
        try:
            (old_dir / name).unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            warnings.append(f"could not delete the past log {old_dir / name}: {error}")
    return warnings
