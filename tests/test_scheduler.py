"""Tests for the scheduler that overlaps conversions with the main line.

A fake pool stands for the worker: its jobs end at once, or only when the
main line waits for them. The real worker process is covered in
`test_workers`.
"""

from __future__ import annotations

import io
from collections import deque
from pathlib import Path

import pytest
from conftest import make_run_config
from pdf_fixtures import text_pages, write_pdf

from raw2md.config import RunConfig
from raw2md.engines import (
    ConversionResult,
    ConvertOptions,
    Engine,
    EngineRegistry,
)
from raw2md.exit_codes import ExitCode
from raw2md.header import ConversionMethod
from raw2md.orchestrator import _engine_page_count, _process_all, run_resume
from raw2md.pipeline import FileResult, Outcome, PreparedFile, RunContext
from raw2md.pipeline import finish_file as _real_finish_file
from raw2md.progress import RunProgress
from raw2md.queue import Queue, QueueItem, save_queue
from raw2md.workers import ConversionJob, Converted, Watch

_BODY = "\n".join(["# Heading", "", "This is plain text for the check.", ""])


class _PdfEngine(Engine):
    @property
    def method(self) -> ConversionMethod:
        return ConversionMethod.BUNDLED

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset({"pdf"})

    def available(self) -> bool:
        return True

    def convert(
        self, source: Path, media_dir: Path, options: ConvertOptions
    ) -> ConversionResult:
        return ConversionResult(body=_BODY)


class _FakePool:
    """A pool with one worker; `instant` ends each job as it is submitted.

    Otherwise a job ends only when the main line waits for it.
    """

    def __init__(self, *, instant: bool) -> None:
        self._registry = EngineRegistry([_PdfEngine()])
        self._instant = instant
        self.submitted: list[int] = []
        self._open: deque[tuple[int, Watch]] = deque()
        self._ended: deque[Converted] = deque()

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    @property
    def workers(self) -> int:
        return 1

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None:
        self.submitted.append(ticket)
        if self._instant:
            self._ended.append(self._end(ticket, watch))
        else:
            self._open.append((ticket, watch))

    def finished(self) -> list[Converted]:
        ended = list(self._ended)
        self._ended.clear()
        return ended

    def wait(self) -> Converted:
        if self._ended:
            return self._ended.popleft()
        return self._end(*self._open.popleft())

    def close(self) -> None:
        pass

    def _end(self, ticket: int, watch: Watch) -> Converted:
        with watch() as on_phase:
            on_phase("fake phase")
        return Converted(ticket, result=ConversionResult(body=_BODY))


def _context(config: RunConfig, pool: _FakePool) -> RunContext:
    return RunContext(
        config=config,
        registry=pool.registry,
        pool=pool,
        progress_stream=io.StringIO(),
    )


def _queue(config: RunConfig, sources: list[Path]) -> Queue:
    return Queue(
        params=config,
        items=tuple(QueueItem(source=src, include_extension=False) for src in sources),
    )


def _record_finishes(
    monkeypatch: pytest.MonkeyPatch, pool: _FakePool
) -> list[tuple[str, list[int]]]:
    """Each file the main line takes, with the tickets submitted by then."""
    taken: list[tuple[str, list[int]]] = []

    def recording(
        prepared: PreparedFile,
        ctx: RunContext,
        progress: RunProgress,
        converted: Converted | None = None,
    ) -> FileResult:
        taken.append((prepared.item.source.name, list(pool.submitted)))
        return _real_finish_file(prepared, ctx, progress, converted)

    monkeypatch.setattr("raw2md.orchestrator.finish_file", recording)
    return taken


def test_the_worker_runs_two_files_ahead_of_the_main_line_and_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = [tmp_path / f"{name}.pdf" for name in "abcd"]
    for src in sources:
        src.write_bytes(b"x")
    config = make_run_config(tmp_path)
    pool = _FakePool(instant=True)
    taken = _record_finishes(monkeypatch, pool)

    results = _process_all(_context(config, pool), _queue(config, sources))

    assert [result.outcome for result in results] == [Outcome.OK] * 4
    # With one worker, two files at most wait converted or converting.
    assert taken == [
        ("a.pdf", [0, 1, 2]),
        ("b.pdf", [0, 1, 2, 3]),
        ("c.pdf", [0, 1, 2, 3]),
        ("d.pdf", [0, 1, 2, 3]),
    ]


def test_a_file_waits_for_the_file_that_holds_its_result_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = []
    for folder in ("one", "two"):
        (tmp_path / folder).mkdir()
        sources.append(tmp_path / folder / "x.pdf")
        sources[-1].write_bytes(b"x")
    # One output folder: both results are `out/x.md`, and the second takes the
    # name only after the first is done.
    config = make_run_config(tmp_path, output_dir=tmp_path / "out")
    pool = _FakePool(instant=True)
    taken = _record_finishes(monkeypatch, pool)

    results = _process_all(_context(config, pool), _queue(config, sources))

    assert [result.outcome for result in results] == [Outcome.OK, Outcome.OK]
    assert taken == [("x.pdf", [0]), ("x.pdf", [0, 1])]


def test_a_file_waits_for_the_file_that_holds_its_media_folder_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The media folder of `report.md.pdf` is `report.md`, the result of the next.
    sources = [tmp_path / "report.md.pdf", tmp_path / "report.pdf"]
    for src in sources:
        src.write_bytes(b"x")
    config = make_run_config(tmp_path)
    pool = _FakePool(instant=True)
    taken = _record_finishes(monkeypatch, pool)

    _process_all(_context(config, pool), _queue(config, sources))

    assert taken == [("report.md.pdf", [0]), ("report.pdf", [0, 1])]


def test_the_summary_keeps_the_queue_order_when_the_main_line_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"x")
    # An md is ready once the queue reaches it, before the conversion ends.
    md = tmp_path / "b.md"
    md.write_bytes(b"\xff not utf-8")
    config = make_run_config(tmp_path)
    pool = _FakePool(instant=False)
    taken = _record_finishes(monkeypatch, pool)

    results = _process_all(_context(config, pool), _queue(config, [pdf, md]))

    assert [name for name, _ in taken] == ["b.md", "a.pdf"]
    assert [result.outcome for result in results] == [Outcome.OK, Outcome.NO_RESULT]


def test_resume_keeps_the_saved_order(home: Path) -> None:
    folder = home / "in"
    folder.mkdir()
    small, large = folder / "a.pdf", folder / "b.pdf"
    small.write_bytes(b"%PDF-")
    large.write_bytes(b"%PDF-" + b"x" * 100)
    config = make_run_config(folder, log_file=True)
    save_queue(_queue(config, [small.resolve(), large.resolve()]))

    code = run_resume(registry=EngineRegistry([_PdfEngine()]))

    assert code == int(ExitCode.SUCCESS)
    log = (home / ".raw2md" / "logs" / "raw2md.log").read_text(encoding="utf-8")
    assert "[1/2] converting a.pdf" in log
    assert "[2/2] converting b.pdf" in log


def test_the_page_count_reads_a_pdf_and_nothing_else(tmp_path: Path) -> None:
    pdf = tmp_path / "a.pdf"
    write_pdf(pdf, text_pages(["one", "two", "three"]))
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    docx = tmp_path / "a.docx"
    docx.write_bytes(b"PK")

    assert _engine_page_count(pdf) == 3
    assert _engine_page_count(broken) is None
    assert _engine_page_count(docx) is None
