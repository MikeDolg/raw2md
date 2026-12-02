"""Tests for the progress reporter: the block, output redirection, progress log."""

from __future__ import annotations

import io
import logging
import sys
import threading

import pytest
from terminal_fakes import FakeTerminal, screen

from raw2md.logging_setup import FilePlaceFilter, file_place, setup_logging
from raw2md.progress import (
    _HEARTBEAT_INTERVAL,
    STAGE_NAMES,
    FileProgress,
    RunProgress,
    _format_elapsed,
    capture_engine_output,
    console_write,
    terminal_size,
)

# ---------------------------------------------------------------------------
# Stage names
# ---------------------------------------------------------------------------


def test_stage_names_are_five() -> None:
    assert len(STAGE_NAMES) == 5


def test_stage_names_values() -> None:
    assert STAGE_NAMES == (
        "conversion",
        "cleaning",
        "quality evaluation",
        "inspection",
        "post-processing",
    )


# ---------------------------------------------------------------------------
# capture_engine_output
# ---------------------------------------------------------------------------


def test_capture_redirects_stdout_to_sink() -> None:
    sink = io.StringIO()
    with capture_engine_output(sink):
        print("hello from engine", end="")  # noqa: T201 -- print is the literal output capture_engine_output intercepts
    assert sink.getvalue() == "hello from engine"


def test_capture_redirects_stderr_to_sink() -> None:
    sink = io.StringIO()
    with capture_engine_output(sink):
        print("err from engine", end="", file=sys.stderr)  # noqa: T201 -- print is the literal output capture_engine_output intercepts
    assert sink.getvalue() == "err from engine"


def test_capture_restores_stdout_after_exit() -> None:
    original = sys.stdout
    with capture_engine_output(io.StringIO()):
        pass
    assert sys.stdout is original


def test_capture_restores_stderr_after_exit() -> None:
    original = sys.stderr
    with capture_engine_output(io.StringIO()):
        pass
    assert sys.stderr is original


def test_capture_no_sink_discards_output() -> None:
    with capture_engine_output(None):
        print("discarded")  # noqa: T201 -- print is the literal output capture_engine_output intercepts
        print("also discarded", file=sys.stderr)  # noqa: T201 -- print is the literal output capture_engine_output intercepts


def test_capture_no_sink_does_not_buffer_in_memory() -> None:
    from raw2md.progress import _NullWriter  # internal; accessed only here

    writer = _NullWriter()
    assert writer.write("large payload" * 1000) == len("large payload" * 1000)
    assert writer.writable()


def test_capture_restores_on_exception() -> None:
    original_out, original_err = sys.stdout, sys.stderr
    with pytest.raises(ValueError), capture_engine_output(io.StringIO()):  # noqa: PT011 -- any exception must be survived; the type/message here is arbitrary
        raise ValueError("boom")
    assert sys.stdout is original_out
    assert sys.stderr is original_err


# ---------------------------------------------------------------------------
# RunProgress: the block
# ---------------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A settable clock for the rate, the redraw throttle, and the elapsed time."""
    now = [1000.0]
    monkeypatch.setattr("raw2md.progress._now", lambda: now[0])
    return now


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> FakeTerminal:
    monkeypatch.setenv("COLUMNS", "60")
    monkeypatch.setenv("LINES", "24")
    return FakeTerminal()


def test_the_block_shows_the_batch_each_engine_line_and_the_main_line(
    terminal: FakeTerminal, clock: list[float]
) -> None:
    with RunProgress(3, workers=2, file=terminal) as progress:
        engine = progress.engine_file("a.pdf")
        engine.set_phase("OCR 3/9")
        main = progress.main_file("b.pdf")
        main.update_stage("inspection")
        main.set_phase("chunk 1/2")
        clock[0] = 1060.0
        progress.advance()
        assert screen(terminal.getvalue()) == [
            "batch     [######--------------] 1/3  1.00 files/min",
            "engine 1  a.pdf  OCR 3/9",
            "engine 2  idle",
            "llm       b.pdf  inspection, chunk 1/2",
        ]
        engine.close()
        main.close()


def test_an_engine_line_shows_the_stage_before_the_first_phase(
    terminal: FakeTerminal,
) -> None:
    with RunProgress(1, file=terminal) as progress, progress.engine_file("a.pdf"):
        assert screen(terminal.getvalue())[1] == "engine 1  a.pdf  conversion"


def test_a_closed_file_frees_its_line_and_the_next_takes_the_first_free_one(
    terminal: FakeTerminal,
) -> None:
    with RunProgress(2, workers=2, file=terminal) as progress:
        first = progress.engine_file("a.pdf")
        second = progress.engine_file("b.pdf")
        first.close()
        third = progress.engine_file("c.pdf")
        assert screen(terminal.getvalue())[1:3] == [
            "engine 1  c.pdf  conversion",
            "engine 2  b.pdf  conversion",
        ]
        second.close()
        third.close()
        assert screen(terminal.getvalue())[1:3] == ["engine 1  idle", "engine 2  idle"]


def test_a_conversion_beyond_the_engine_lines_gets_a_line_of_its_own(
    terminal: FakeTerminal,
) -> None:
    with (
        RunProgress(2, workers=1, file=terminal) as progress,
        progress.engine_file("a.pdf"),
        progress.engine_file("b.pdf"),
    ):
        assert screen(terminal.getvalue())[2] == "engine 2  b.pdf  conversion"


def test_engine_lines_beyond_the_terminal_height_are_counted_on_the_last_line(
    terminal: FakeTerminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LINES", "5")
    with RunProgress(4, workers=3, file=terminal):
        assert screen(terminal.getvalue()) == [
            "batch     [--------------------] 0/4  ? files/min",
            "engine 1  idle",
            "llm       idle",
            "... 2 more engine workers",
        ]


def test_a_long_name_gives_way_to_the_status(
    terminal: FakeTerminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    name = "a-very-long-name-of-a-scanned-book.pdf"
    with RunProgress(1, file=terminal) as progress, progress.main_file(name) as main:
        main.update_stage("quality evaluation")
        line = screen(terminal.getvalue())[2]
    assert line == "llm       a-very...  quality evaluation"
    assert len(line) == 39


def test_a_wide_character_takes_two_columns_of_the_line(
    terminal: FakeTerminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    name = "漢字" * 20 + ".pdf"
    with RunProgress(1, file=terminal) as progress, progress.main_file(name) as main:
        main.update_stage("cleaning")
        line = screen(terminal.getvalue())[2]
    assert line.endswith("...  cleaning")
    assert sum(2 if ord(char) > 0x2E80 else 1 for char in line) <= 39


def test_no_block_is_drawn_off_a_terminal() -> None:
    stream = io.StringIO()
    with RunProgress(2, file=stream) as progress:
        with progress.engine_file("a.pdf") as engine:
            engine.set_phase("OCR 1/9")
        with progress.main_file("a.pdf") as main:
            main.update_stage("cleaning")
        progress.advance()
    assert stream.getvalue() == ""


def test_console_lines_go_above_the_block(terminal: FakeTerminal) -> None:
    with RunProgress(1, workers=1, file=terminal):
        console_write(["WARNING: first", "  second"], terminal)
        assert screen(terminal.getvalue()) == [
            "WARNING: first",
            "  second",
            "batch     [--------------------] 0/1  ? files/min",
            "engine 1  idle",
            "llm       idle",
        ]


def test_the_closed_block_leaves_only_the_console_lines(terminal: FakeTerminal) -> None:
    with RunProgress(1, file=terminal):
        console_write(["WARNING: kept"], terminal)
    console_write(["INFO: after the block"], terminal)
    assert screen(terminal.getvalue()) == [
        "WARNING: kept",
        "INFO: after the block",
        "",
    ]


def test_console_lines_without_a_block_go_through_tqdm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tqdm

    calls: list[str] = []
    monkeypatch.setattr(
        tqdm.tqdm, "write", staticmethod(lambda s, file=None, **kw: calls.append(s))
    )
    stream = FakeTerminal()
    with RunProgress(1, file=FakeTerminal()):
        console_write(["WARNING: elsewhere"], stream)
    assert calls == ["WARNING: elsewhere"]
    assert stream.getvalue() == ""


def test_a_new_stage_drops_the_phase(terminal: FakeTerminal) -> None:
    with RunProgress(1, file=terminal) as progress, progress.main_file("a.pdf") as main:
        main.update_stage("conversion")
        main.set_phase("tables")
        main.update_stage("cleaning")
        assert screen(terminal.getvalue())[2] == "llm       a.pdf  cleaning"


class _BrokenTerminal(FakeTerminal):
    def write(self, s: str) -> int:
        raise OSError("the console is gone")


def test_a_broken_console_turns_the_block_off() -> None:
    stream = _BrokenTerminal()
    with RunProgress(1, file=stream) as progress, progress.main_file("a.pdf") as main:
        main.update_stage("cleaning")
        assert not progress.write_lines(["WARNING: lost"])


@pytest.mark.parametrize(
    ("columns", "lines", "size"),
    [(None, None, (80, 24)), ("42", "9", (42, 9)), ("x", "0", (80, 24))],
)
def test_terminal_size_reads_the_environment_first(
    monkeypatch: pytest.MonkeyPatch,
    columns: str | None,
    lines: str | None,
    size: tuple[int, int],
) -> None:
    for name, value in (("COLUMNS", columns), ("LINES", lines)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert terminal_size(io.StringIO()) == size


# ---------------------------------------------------------------------------
# engine phase sniffing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("Recognizing Layout:  50%|#####     | 1/2 [00:01<00:01]", "layout"),
        ("Detecting bboxes: 100%|##########| 2/2", "detection"),
        ("Running OCR Error Detection:   0%|", "OCR check"),
        ("Recognizing Text:  25%|##", "OCR"),
        ("Recognizing tables: 100%|##########|", "tables"),
    ],
)
def test_engine_phase_label_known(line: str, label: str) -> None:
    from raw2md.progress import _engine_phase_label

    assert _engine_phase_label(line) == label


def test_engine_phase_label_unknown_progress_line_is_generic() -> None:
    # An unnamed tqdm description still marks an engine step.
    from raw2md.progress import _engine_phase_label

    line = "Loading model shards:  30%|###   | 3/10"
    assert _engine_phase_label(line) == "raw2md-engine"


def test_engine_phase_label_non_progress_line_is_ignored() -> None:
    from raw2md.progress import _engine_phase_label

    assert _engine_phase_label("some warning about a font") is None
    assert _engine_phase_label("") is None


def test_phase_sniffer_forwards_output_to_underlying() -> None:
    from raw2md.progress import _PhaseSniffer

    sink = io.StringIO()
    sniffer = _PhaseSniffer(sink, lambda _label: None)
    sniffer.write("Recognizing Layout: 100%|##|\n")
    assert sink.getvalue() == "Recognizing Layout: 100%|##|\n"


def test_phase_sniffer_reports_each_counter() -> None:
    from raw2md.progress import _PhaseSniffer

    seen: list[str] = []
    sniffer = _PhaseSniffer(io.StringIO(), seen.append)
    sniffer.write("\rRecognizing Text:  10%|# | 340/1200 [00:01<00:09]")
    sniffer.write("\rRecognizing Text:  20%|##| 341/1200 [00:02<00:09]")
    sniffer.write("plain log line, no phase")
    sniffer.write("\rRecognizing tables: 100%|##|")
    assert seen == ["OCR 340/1200", "OCR 341/1200", "tables"]


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("Recognizing Text:  28%|##| 340/1200 [00:01<00:09]", "OCR 340/1200"),
        ("Recognizing Text: 100%|##| 2/2", "OCR 2/2"),
        ("Recognizing Text: 340it [00:01, 5it/s]%|", "OCR"),
        ("Loading model shards:  30%|###| 3/10 [00:01]", "raw2md-engine 3/10"),
    ],
)
def test_engine_phase_progress_appends_counter(line: str, label: str) -> None:
    from raw2md.progress import _engine_phase_progress

    assert _engine_phase_progress(line) == label


def test_engine_phase_progress_ignores_non_progress_line() -> None:
    from raw2md.progress import _engine_phase_progress

    assert _engine_phase_progress("a warning") is None


def test_a_repeated_phase_does_not_redraw(
    terminal: FakeTerminal, clock: list[float]
) -> None:
    with RunProgress(1, file=terminal) as progress, progress.main_file("a.pdf") as main:
        main.set_phase("OCR 1/9")
        size = len(terminal.getvalue())
        main.set_phase("OCR 1/9")
        assert len(terminal.getvalue()) == size


def test_a_counter_change_redraws_once_a_second(
    terminal: FakeTerminal, clock: list[float]
) -> None:
    with RunProgress(1, file=terminal) as progress, progress.main_file("a.pdf") as main:
        main.set_phase("OCR 1/9")
        size = len(terminal.getvalue())
        clock[0] += 0.5
        main.set_phase("OCR 2/9")
        assert len(terminal.getvalue()) == size
        clock[0] += 0.7
        main.set_phase("OCR 3/9")
        assert screen(terminal.getvalue())[2] == "llm       a.pdf  OCR 3/9"


def test_a_phase_name_change_redraws_at_once(
    terminal: FakeTerminal, clock: list[float]
) -> None:
    with RunProgress(1, file=terminal) as progress, progress.main_file("a.pdf") as main:
        main.set_phase("OCR 1/9")
        main.set_phase("tables 1/4")
        assert screen(terminal.getvalue())[2] == "llm       a.pdf  tables 1/4"


def test_capture_engine_output_on_phase_reports_phases() -> None:
    seen: list[str] = []
    sink = io.StringIO()
    with capture_engine_output(sink, on_phase=seen.append):
        print("\rRecognizing Layout: 100%|##|", end="", file=sys.stderr)  # noqa: T201 -- print is the literal output capture_engine_output intercepts
        print("\rRecognizing tables: 100%|##|", end="", file=sys.stderr)  # noqa: T201 -- print is the literal output capture_engine_output intercepts
    assert seen == ["layout", "tables"]
    assert "Recognizing Layout" in sink.getvalue()


def test_capture_engine_output_without_on_phase_is_unchanged() -> None:
    sink = io.StringIO()
    with capture_engine_output(sink):
        print("Recognizing Layout: 100%|##|", end="", file=sys.stderr)  # noqa: T201 -- print is the literal output capture_engine_output intercepts
    assert sink.getvalue() == "Recognizing Layout: 100%|##|"


# ---------------------------------------------------------------------------
# progress log
# ---------------------------------------------------------------------------

_PROGRESS_LOGGER = "raw2md.progress"


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == _PROGRESS_LOGGER]


def _file(name: str, heartbeat_interval: float = _HEARTBEAT_INTERVAL) -> FileProgress:
    """A main-line file of a block that draws nowhere."""
    progress = RunProgress(1, file=io.StringIO(), heartbeat_interval=heartbeat_interval)
    return progress.main_file(name)


class _RecordWaiter(logging.Handler):
    """Sets `reached` once the logger has emitted `count` records."""

    def __init__(self, count: int) -> None:
        super().__init__(logging.DEBUG)
        self._count = count
        self.messages: list[str] = []
        self.records: list[logging.LogRecord] = []
        self.reached = threading.Event()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.messages.append(record.getMessage())
        if len(self.messages) >= self._count:
            self.reached.set()


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.0, "0:00"),
        (754.9, "12:34"),
        (3599.0, "59:59"),
        (3600.0, "1:00:00"),
        (3754.0, "1:02:34"),
    ],
)
def test_format_elapsed(seconds: float, text: str) -> None:
    assert _format_elapsed(seconds) == text


def test_progress_log_records_stage_and_phase(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("raw2md.progress._now", lambda: clock[0])
    caplog.set_level(logging.DEBUG, logger=_PROGRESS_LOGGER)
    with _file("book.pdf") as fp:
        fp.update_stage("conversion")
        clock[0] = 1754.0
        fp.set_phase("OCR 340/1200")
    assert _messages(caplog) == [
        "book.pdf: conversion, 0:00",
        "book.pdf: conversion, OCR 340/1200, 12:34",
    ]
    assert all(r.levelno == logging.DEBUG for r in caplog.records)


def test_progress_log_skips_a_counter_change_and_a_repeated_stage(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("raw2md.progress._now", lambda: clock[0])
    caplog.set_level(logging.DEBUG, logger=_PROGRESS_LOGGER)
    with _file("book.pdf") as fp:
        fp.update_stage("conversion")
        fp.set_phase("OCR 1/9")
        clock[0] = 1005.0  # past the redraw throttle: only the log stays silent
        fp.set_phase("OCR 2/9")
        fp.set_phase("tables 1/4")
        fp.update_stage("conversion")
    assert _messages(caplog) == [
        "book.pdf: conversion, 0:00",
        "book.pdf: conversion, OCR 1/9, 0:00",
        "book.pdf: conversion, tables 1/4, 0:05",
    ]


def test_progress_log_heartbeat_repeats_the_current_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger(_PROGRESS_LOGGER)
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    waiter = _RecordWaiter(count=4)
    # The heartbeat thread keeps the place of the file that opened the line.
    waiter.addFilter(FilePlaceFilter())
    logger.addHandler(waiter)
    try:
        with (
            file_place(1, 3),
            _file("book.pdf", heartbeat_interval=0.01) as fp,
        ):
            fp.update_stage("conversion")
            fp.set_phase("OCR 7/9")
            assert waiter.reached.wait(timeout=10)
    finally:
        logger.removeHandler(waiter)
    assert waiter.messages[-1].startswith("book.pdf: conversion, OCR 7/9, ")
    assert {record.__dict__["file_place"] for record in waiter.records} == {"[1/3] "}


def test_progress_heartbeat_stops_at_close() -> None:
    fp = _file("book.pdf", heartbeat_interval=0.01)
    assert fp._heartbeat.is_alive()
    fp.close()
    assert not fp._heartbeat.is_alive()


@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_progress_heartbeat_stops_when_the_body_raises(
    error: type[BaseException],
) -> None:
    with (
        pytest.raises(error),
        _file("book.pdf", heartbeat_interval=0.01) as fp,
    ):
        raise error
    assert not fp._heartbeat.is_alive()


def test_progress_log_stays_off_the_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tqdm

    calls: list[str] = []
    monkeypatch.setattr(
        tqdm.tqdm, "write", staticmethod(lambda s, file=None, **kw: calls.append(s))
    )
    logger = logging.getLogger("raw2md")
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    monkeypatch.setattr(logger, "handlers", [])
    setup_logging(log_file=False)
    console = logger.handlers[0]
    waiter = _RecordWaiter(count=3)
    logger.addHandler(waiter)
    try:
        with _file("book.pdf", heartbeat_interval=0.01) as fp:
            fp.update_stage("conversion")
            fp.set_phase("OCR 1/9")
            assert waiter.reached.wait(timeout=10)
    finally:
        console.close()
    assert calls == []
