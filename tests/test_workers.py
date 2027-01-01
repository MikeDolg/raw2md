"""Tests for the worker process that converts each file through its engine.

The fake registry of `worker_fakes` runs in a real spawned worker, as on a
user's machine; the in-process pool is covered by the orchestrator and
pipeline tests.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import multiprocessing
import os
import pickle
import re
import sys
import threading
import time
import types
from collections.abc import Sequence
from pathlib import Path

import psutil
import pytest
from conftest import make_run_config
from terminal_fakes import FakeTerminal, screen
from worker_fakes import (
    ASSEMBLED_PDF,
    NOISY_CONVERT,
    NOISY_DESCRIPTOR,
    NOISY_PRINT,
    NOISY_WARNING,
    REPORT_VARIABLE,
    OutOfMemoryError,
    child_marker,
    fake_probe,
    fake_registry,
    fake_report,
    noisy_registry,
    release_marker,
    started_marker,
)

from raw2md.cli import main
from raw2md.config import RunConfig
from raw2md.exit_codes import ExitCode
from raw2md.header import ResultStatus, from_yaml_block
from raw2md.llm import MediaPart
from raw2md.llm.base import Availability, Part, Provider
from raw2md.llm.inspection.common import InspectOperation
from raw2md.orchestrator import _process_all, run, run_resume
from raw2md.paths import queue_file
from raw2md.pipeline import FileResult, Outcome, PreparedFile, RunContext, process_file
from raw2md.progress import RunProgress
from raw2md.queue import Queue, QueueItem, save_queue
from raw2md.resources import ProcessCores, WorkerReport
from raw2md.settings import DEFAULT_SETTINGS, ModelConfig
from raw2md.workers import (
    _AT_OCR_PROGRESS,
    ConversionJob,
    Converted,
    ProcessPool,
    Watch,
    WorkerSpec,
    _convert,
    _Done,
    _Driver,
    _EventLogHandler,
    _Log,
    _out_of_memory,
    _OutOfMemory,
    _Report,
    _Reporter,
    _set_torch_threads,
    _Task,
    _Worker,
)

_PDF_STUB = b"%PDF-1.4 stub"


@pytest.fixture
def fake_workers(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spawn workers with the fake registry; the run folder goes under `home`."""
    monkeypatch.setattr("raw2md.orchestrator._worker_registry", fake_registry)
    monkeypatch.setattr("raw2md.orchestrator._worker_probe", fake_probe)
    root = home / "tmp"
    root.mkdir()
    monkeypatch.setattr("raw2md.orchestrator.select_temp_root", lambda: root)


def _log_text(home: Path) -> str:
    return (home / ".raw2md" / "logs" / "raw2md.log").read_text(encoding="utf-8")


def _worker_pid(log: str, name: str) -> int:
    pids = _worker_pids(log, name)
    assert pids
    return pids[0]


def _worker_pids(log: str, name: str) -> list[int]:
    """The process of each conversion of `name`, in the order of the log."""
    pattern = rf"fake engine read {re.escape(name)} in process (\d+)"
    return [int(match) for match in re.findall(pattern, log)]


def test_a_worker_process_converts_the_file(home: Path, fake_workers: None) -> None:
    src = home / "a.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    assert (home / "a.md").is_file()
    log = _log_text(home)
    # The worker's own record reaches the log file of the run.
    assert _worker_pid(log, "a.pdf") != os.getpid()
    # A phase of the worker's engine reaches the file bar of this process.
    assert "a.pdf: conversion, fake phase 1/2" in log
    assert multiprocessing.active_children() == []


def test_an_engine_failure_in_the_worker_is_a_conversion_error(
    home: Path, fake_workers: None
) -> None:
    src = home / "fail.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.CONVERSION_ERROR)
    assert not (home / "fail.md").exists()
    log = _log_text(home)
    assert "ERROR raw2md: [1/1] failed fail.pdf: fake failure: fail.pdf" in log


def test_an_unexpected_worker_error_logs_its_traceback_to_the_file_only(
    home: Path, fake_workers: None, capsys: pytest.CaptureFixture[str]
) -> None:
    src = home / "crash.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.CONVERSION_ERROR)
    assert not (home / "crash.md").exists()
    log = _log_text(home)
    assert "failed crash.pdf: unexpected error" in log
    # The worker's traceback, not only the main process's one.
    assert 'in _act\n    raise RuntimeError(f"fake crash' in log
    assert "RuntimeError: fake crash: crash.pdf" in log
    err = capsys.readouterr().err
    assert "failed crash.pdf: unexpected error" in err
    assert "Traceback" not in err


def test_a_worker_that_ends_fails_its_file_and_a_new_one_converts_the_next(
    home: Path, fake_workers: None
) -> None:
    folder = home / "in"
    folder.mkdir()
    (folder / "exit.pdf").write_bytes(_PDF_STUB)
    (folder / "next.pdf").write_bytes(_PDF_STUB)

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.PARTIAL_BATCH_ERROR)
    assert not (folder / "exit.md").exists()
    assert (folder / "next.md").is_file()
    log = _log_text(home)
    # The lone worker makes way for a new one, which the file ends again.
    assert (
        "the conversion worker exited with code 3 on exit.pdf; the file goes "
        "back to the queue, a new engine worker takes it"
    ) in log
    assert len(_worker_pids(log, "exit.pdf")) == 2
    assert "failed exit.pdf: unexpected error" in log
    assert multiprocessing.active_children() == []


def test_the_output_of_a_worker_stays_off_the_console_until_its_end_reaches_the_log(
    home: Path,
    fake_workers: None,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    # Wide enough that the warning on the console does not wrap.
    monkeypatch.setenv("COLUMNS", "400")
    monkeypatch.setattr("raw2md.orchestrator._worker_registry", noisy_registry)
    src = home / "noisy.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.CONVERSION_ERROR)
    console = "".join(capfd.readouterr())
    assert NOISY_PRINT not in console
    assert NOISY_DESCRIPTOR not in console
    assert NOISY_CONVERT not in console
    # A warning of the worker reaches the console through the main process.
    assert f"UserWarning: {NOISY_WARNING}" in console
    log = _log_text(home)
    tail = log.split(
        "DEBUG raw2md: [1/1] the last output of the conversion worker in "
        "engine-1.out:\n"
    )[1]
    assert (
        f"{NOISY_PRINT}\n{NOISY_PRINT}\n{NOISY_CONVERT}\n{NOISY_DESCRIPTOR}\n" in tail
    )


def test_worker_records_carry_the_place_of_their_file(
    home: Path, fake_workers: None
) -> None:
    folder = home / "in"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(_PDF_STUB)
    (folder / "b.pdf").write_bytes(_PDF_STUB)

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert "INFO raw2md: [1/2] fake engine read a.pdf" in log
    assert "INFO raw2md: [2/2] fake engine read b.pdf" in log
    assert "DEBUG raw2md.progress: [2/2] b.pdf: conversion, fake phase 1/2" in log


class _RecordingProvider(Provider):
    """Answers every inspection request with no edits and keeps its parts.

    With `wait_for`, a request first waits up to a few seconds for that file.
    """

    def __init__(self, wait_for: Path | None = None) -> None:
        super().__init__(
            ModelConfig(
                access="claude_cli",
                model="fake",
                key_env=None,
                command="fake",
                rpm=None,
                tpm=None,
                rpd=None,
            )
        )
        self.parts: list[tuple[Part, ...]] = []
        self._wait_for = wait_for
        self.found: list[bool] = []

    def available(self) -> Availability:
        return Availability(True)

    def generate(self, prompt: str, parts: Sequence[Part] = ()) -> str:
        self.parts.append(tuple(parts))
        if self._wait_for is not None:
            deadline = time.monotonic() + 30
            while not self._wait_for.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.found.append(self._wait_for.exists())
        return json.dumps({"edits": []})


def _worker_pool(config: RunConfig, temp_root: Path) -> ProcessPool:
    """A pool of the fake registry; `temp_root` is the run folder, as in a run."""
    temp_root.mkdir(exist_ok=True)
    return ProcessPool(
        WorkerSpec(
            config=config,
            temp_root=temp_root,
            recognition_batch_size=None,
            caption_labels=(),
            registry_factory=fake_registry,
        )
    )


def test_the_worker_converts_the_next_file_while_the_main_line_holds_one(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    first, second = folder / "a.pdf", folder / "b.pdf"
    first.write_bytes(_PDF_STUB)
    second.write_bytes(_PDF_STUB)
    config = make_run_config(folder, llm_inspection="insp")
    # The inspection of the first file waits for the second conversion.
    provider = _RecordingProvider(wait_for=started_marker(second))
    pool = _worker_pool(config, tmp_path / "tmp")
    queue = Queue(
        params=config,
        items=tuple(
            QueueItem(source=f, include_extension=False) for f in (first, second)
        ),
    )
    try:
        results = _process_all(
            RunContext(
                config=config,
                registry=pool.registry,
                pool=pool,
                progress_stream=io.StringIO(),
                inspection=InspectOperation(
                    provider=provider, prompt="INSPECT", model_key="insp"
                ),
                temp_root=tmp_path / "tmp",
            ),
            queue,
        )
    finally:
        pool.close()

    assert [result.outcome for result in results] == [Outcome.OK, Outcome.OK]
    assert provider.found[0]


def test_the_scratch_folder_outlives_the_conversion_in_the_worker(
    tmp_path: Path,
) -> None:
    # Inspection reads the pdf that the worker's djvu route left there.
    src = tmp_path / "a.djvu"
    src.write_bytes(b"AT&TFORM stub")
    temp_root = tmp_path / "tmp"
    config = make_run_config(src, llm_inspection="insp")
    provider = _RecordingProvider()
    pool = _worker_pool(config, temp_root)
    try:
        result = process_file(
            QueueItem(source=src, include_extension=False),
            RunContext(
                config=config,
                registry=pool.registry,
                pool=pool,
                progress_stream=io.StringIO(),
                inspection=InspectOperation(
                    provider=provider, prompt="INSPECT", model_key="insp"
                ),
                temp_root=temp_root,
            ),
        )
    finally:
        pool.close()

    assert result.outcome is Outcome.OK
    sent = [part.data for part in provider.parts[0] if isinstance(part, MediaPart)]
    assert sent == [ASSEMBLED_PDF]
    # Only the output file of the worker stays; the run folder holds it.
    assert [path.name for path in temp_root.iterdir()] == ["engine-1.out"]


def test_the_engine_line_shows_the_phases_of_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    src = tmp_path / "a.pdf"
    src.write_bytes(_PDF_STUB)
    config = make_run_config(src)
    terminal = FakeTerminal()
    pool = _worker_pool(config, tmp_path / "tmp")
    try:
        results = _process_all(
            RunContext(
                config=config,
                registry=pool.registry,
                pool=pool,
                progress_stream=terminal,
                temp_root=tmp_path / "tmp",
            ),
            Queue(
                params=config, items=(QueueItem(source=src, include_extension=False),)
            ),
        )
    finally:
        pool.close()

    assert [result.outcome for result in results] == [Outcome.OK]
    output = terminal.getvalue()
    assert "engine 1 · a.pdf:" in output
    assert "| 1/2 [fake phase]" in output
    assert "llm · a.pdf:" in output
    assert "| 2/2 [quality evaluation]" in output
    assert "| 1/1 [" in output
    # The block is gone once the run ends.
    assert screen(output) == [""]


def _fake_spec(tmp_path: Path) -> WorkerSpec:
    return WorkerSpec(
        config=make_run_config(tmp_path),
        temp_root=tmp_path,
        recognition_batch_size=None,
        caption_labels=(),
        registry_factory=fake_registry,
    )


def _job(src: Path) -> ConversionJob:
    return ConversionJob(
        source=src,
        media_dir=src.with_suffix(""),
        extract_media=False,
        mark_pages=False,
        scratch_dir=None,
        debug_dir=None,
    )


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def test_a_worker_without_its_output_file_warns_and_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _ListHandler()
    monkeypatch.setattr(logging.getLogger("raw2md"), "handlers", [handler])
    src = tmp_path / "a.pdf"
    src.write_bytes(_PDF_STUB)
    worker = _Worker.start(_fake_spec(tmp_path), tmp_path / "missing" / "engine-1.out")
    try:
        worker.jobs.put(_Task(_job(src)))
        reply = worker.next_reply(lambda _phase: None, lambda _report: None)
    finally:
        worker.stop()
    assert isinstance(reply, _Done)
    assert any(
        message.startswith("the output of the conversion worker stays on the console")
        for message in handler.messages
    )


def test_ctrl_c_in_the_worker_ends_it_without_a_traceback(tmp_path: Path) -> None:
    src = tmp_path / "interrupt.pdf"
    src.write_bytes(_PDF_STUB)
    worker = _Worker.start(_fake_spec(tmp_path), tmp_path / "engine-1.out")
    try:
        worker.jobs.put(_Task(_job(src)))
        assert worker.next_reply(lambda _phase: None, lambda _report: None) is None
    finally:
        worker.stop()
    # A traceback out of the process target would give the code 1.
    assert worker.exitcode == 0


def _status(path: Path) -> ResultStatus | None:
    header = from_yaml_block(path.read_text(encoding="utf-8"))
    assert header is not None
    return header.status


def test_ctrl_c_stops_the_worker_and_keeps_the_queue(
    home: Path, fake_workers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the main process gets Ctrl+C here, so the worker must be stopped.
    monkeypatch.setattr("raw2md.workers._STOP_SECONDS", 0.5)
    folder = home / "in"
    folder.mkdir()
    first, slow = folder / "a.pdf", folder / "slow.pdf"
    # The larger file goes first: the worker converts the slow one meanwhile.
    first.write_bytes(_PDF_STUB + b" " * 64)
    slow.write_bytes(_PDF_STUB)

    def interrupted(
        prepared: PreparedFile,
        ctx: RunContext,
        progress: RunProgress,
        converted: object = None,
    ) -> FileResult:
        marker = started_marker(slow)
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr("raw2md.orchestrator.finish_file", interrupted)
    started = time.monotonic()

    code = main([str(folder)])

    assert code == 130
    assert started_marker(slow).exists()
    # The worker was stopped, not waited for until the slow file released.
    assert time.monotonic() - started < 30
    assert multiprocessing.active_children() == []
    assert queue_file().exists()
    assert _status(folder / "a.md") is ResultStatus.IN_PROGRESS
    assert _status(folder / "slow.md") is ResultStatus.IN_PROGRESS
    # The run folder goes once the worker that used it is gone.
    assert list((home / "tmp").iterdir()) == []


# --- more than one worker -----------------------------------------------------

_GIB = 1024**3


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine of 8 physical cores and 64 GB of available RAM."""
    monkeypatch.setattr(
        "raw2md.workers.process_cores", lambda: ProcessCores(8, "physical cores")
    )
    monkeypatch.setattr("raw2md.workers.available_ram", lambda: 64 * _GIB)


@pytest.fixture
def quota_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A container whose CPU quota gives 4 cores; the machine has more."""
    monkeypatch.setattr(
        "raw2md.workers.process_cores", lambda: ProcessCores(4, "cgroup quota")
    )
    monkeypatch.setattr("raw2md.workers.available_ram", lambda: 64 * _GIB)


class _QueuedAheadPool(ProcessPool):
    """A pool whose first conversion starts once a second job is submitted."""

    def __init__(self, spec: WorkerSpec) -> None:
        super().__init__(spec)
        self._submitted = 0
        self._second_submitted = threading.Event()

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None:
        super().submit(ticket, job, watch)
        self._submitted += 1
        if self._submitted == 2:
            self._second_submitted.set()

    def _convert(
        self, driver: _Driver, ticket: int, job: ConversionJob, watch: Watch
    ) -> Converted | None:
        assert self._second_submitted.wait(30), "no second job came"
        return super()._convert(driver, ticket, job, watch)


@pytest.fixture
def queued_ahead(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a job wait while the first one converts.

    The pool considers a second worker only for a waiting job. A stub converts
    so fast that a slow disk could otherwise delay the second job past it.
    """
    monkeypatch.setattr("raw2md.orchestrator.ProcessPool", _QueuedAheadPool)


def _pdf_folder(home: Path, *names: str) -> Path:
    """A folder of pdf stubs; the first name is the largest, so it goes first."""
    folder = home / "in"
    folder.mkdir()
    for padding, name in enumerate(reversed(names)):
        (folder / name).write_bytes(_PDF_STUB + b" " * padding)
    return folder


def test_a_measured_worker_lets_a_second_one_start(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report(resident=2 * _GIB))
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert (
        "INFO raw2md: engine workers: 2 of auto; device cpu, "
        "available RAM 64.0 GB, worker memory 2.0 GB; cores 8 (physical cores)"
    ) in log
    pids = {_worker_pid(log, name) for name in ("a.pdf", "b.pdf", "c.pdf")}
    assert len(pids) == 2
    # The first file ran alone with the torch default; later ones share the
    # eight cores between two workers.
    assert "read a.pdf in process" in log
    assert re.search(r"read a\.pdf in process \d+, threads None", log)
    assert re.search(r"read b\.pdf in process \d+, threads 4", log)
    assert multiprocessing.active_children() == []


def test_a_second_worker_starts_at_the_first_ocr_progress(
    home: Path, fake_workers: None, machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report(resident=2 * _GIB))
    # The OCR phase of the first file goes on until another file starts.
    folder = _pdf_folder(home, "ocr.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert "fake engine saw another file start" in log
    early = log.index(
        "DEBUG raw2md: [1/3] engine worker 1 measured at the first OCR progress: "
        "device cpu, memory 2.0 GB"
    )
    added = log.index("INFO raw2md: engine workers: 2 of auto")
    late = log.index("engine worker 1 measured at the end of the first OCR phase")
    assert early < added < late
    assert log.count("engine worker 1 measured") == 2
    pids = {_worker_pid(log, name) for name in ("ocr.pdf", "b.pdf", "c.pdf")}
    assert len(pids) == 2


def _gib_report(peak: int, free: int) -> _Report:
    return _Report(
        WorkerReport("cuda", _GIB, peak_vram=peak * _GIB, free_vram=free * _GIB),
        "a moment",
    )


def test_the_late_measure_raises_the_peak_for_the_next_worker(
    tmp_path: Path,
    machine: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pool = ProcessPool(_fake_spec(tmp_path))
    first = _Driver(1, busy=True)
    pool._drivers = [first]
    added: list[_Driver] = []

    def add_driver() -> None:
        driver = _Driver(len(pool._drivers) + 1, busy=True)
        pool._drivers.append(driver)
        added.append(driver)

    monkeypatch.setattr(pool, "_add_driver", add_driver)
    job = _job(tmp_path / "a.pdf")
    for ticket in (1, 2):
        pool._pending.append(
            (ticket, job, lambda: contextlib.nullcontext(lambda phase: None))
        )

    with caplog.at_level(logging.DEBUG, logger="raw2md"):
        # The early peak of 2 GB leaves room in 3 GB of free VRAM.
        pool._on_report(first, _gib_report(peak=2, free=3))
        assert len(added) == 1
        pool._on_report(first, _gib_report(peak=3, free=3))
        pool._on_report(added[0], _gib_report(peak=2, free=3))

    assert len(added) == 1
    assert (
        "engine workers: 2 of auto; free VRAM 3.0 GB is under 1.2 x 3.0 GB, "
        "the peak of a worker; cores 8 (physical cores)"
    ) in caplog.text
    assert (
        "engine worker 1 measured at a moment: device cuda, peak VRAM 3.0 GB, "
        "free VRAM 3.0 GB, memory 1.0 GB"
    ) in caplog.text


def test_an_early_refusal_waits_for_the_late_measure(
    tmp_path: Path, machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = ProcessPool(_fake_spec(tmp_path))
    first = _Driver(1, busy=True)
    pool._drivers = [first]
    added: list[_Driver] = []

    def add_driver() -> None:
        driver = _Driver(len(pool._drivers) + 1, busy=True)
        pool._drivers.append(driver)
        added.append(driver)

    monkeypatch.setattr(pool, "_add_driver", add_driver)
    job = _job(tmp_path / "a.pdf")
    pool._pending.append((1, job, lambda: contextlib.nullcontext(lambda phase: None)))
    early = _gib_report(peak=2, free=1)
    pool._on_report(first, _Report(early.report, _AT_OCR_PROGRESS))

    assert added == []
    assert not pool._adding_stopped

    pool._on_report(first, _gib_report(peak=2, free=6))

    assert len(added) == 1


def test_a_job_that_ends_after_its_early_measure_makes_the_refusal_final(
    tmp_path: Path, machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = ProcessPool(_fake_spec(tmp_path))
    first = _Driver(1, busy=True)
    pool._drivers = [first]
    job = _job(tmp_path / "a.pdf")
    pool._pending.append((1, job, lambda: contextlib.nullcontext(lambda phase: None)))
    early = _gib_report(peak=2, free=1)
    pool._on_report(first, _Report(early.report, _AT_OCR_PROGRESS))

    pool._after_job(first, job)

    assert pool._adding_stopped


def test_a_quota_refuses_a_worker_the_cores_do_not_cover(
    home: Path,
    fake_workers: None,
    quota_machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "raw2md.workers.process_cores", lambda: ProcessCores(3, "cgroup quota")
    )
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    assert (
        "WARNING raw2md: engine workers: 1 of auto; worker 2 needs 4 cores; "
        "cores 3 (cgroup quota)"
    ) in _log_text(home)


def test_threads_follow_the_quota_with_one_worker(
    home: Path, fake_workers: None, quota_machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "b.pdf")

    code = run(make_run_config(folder, log_file=True, threads=1))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert re.search(r"read a\.pdf in process \d+, threads 4", log)
    assert re.search(r"read b\.pdf in process \d+, threads 4", log)


def test_one_worker_keeps_the_torch_default_without_a_limit(
    home: Path, fake_workers: None, machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "b.pdf")

    code = run(make_run_config(folder, log_file=True, threads=1))

    assert code == int(ExitCode.SUCCESS)
    assert re.search(r"read a\.pdf in process \d+, threads None", _log_text(home))


def test_one_asked_worker_measures_nothing(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True, threads=1))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert "fake probe measured" not in log
    assert "INFO raw2md: engine workers: 1, as -t 1 asks" in log
    assert len({_worker_pid(log, name) for name in ("a.pdf", "b.pdf")}) == 1


def test_a_resume_takes_the_threads_of_its_own_command(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")
    items = tuple(
        QueueItem(source=folder / name, include_extension=False)
        for name in ("a.pdf", "b.pdf", "c.pdf")
    )
    # The interrupted run asked for more workers.
    config = make_run_config(folder, log_file=True, threads=4)
    save_queue(Queue(params=config, items=items))

    code = run_resume(threads=1)

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert "engine workers: 1, as -t 1 asks" in log
    assert "fake probe measured" not in log


def test_an_asked_count_above_the_ram_stops_with_the_numbers(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report(resident=60 * _GIB))
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True, threads=6))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert (
        "WARNING raw2md: engine workers: 1 of -t 6; available RAM 64.0 GB is "
        "under 1.2 x 60.0 GB, the memory of a worker"
    ) in log
    assert len({_worker_pid(log, name) for name in ("a.pdf", "b.pdf")}) == 1


def _write_max_threads(home: Path, value: int) -> None:
    settings = json.loads(json.dumps(DEFAULT_SETTINGS))
    settings["raw2md-engine"]["max_threads"] = value
    path = home / ".raw2md" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


def test_max_threads_caps_auto_but_not_an_asked_count(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    _write_max_threads(home, 1)
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    assert run(make_run_config(folder, log_file=True)) == int(ExitCode.SUCCESS)
    assert (
        "WARNING raw2md: engine workers: 1 of auto; settings.json caps "
        "raw2md-engine.max_threads at 1"
    ) in _log_text(home)

    for name in ("a", "b", "c"):
        (folder / f"{name}.md").unlink()
    assert run(make_run_config(folder, log_file=True, threads=2)) == int(
        ExitCode.SUCCESS
    )
    assert "engine workers: 2 of -t 2" in _log_text(home)


def test_apple_mps_keeps_one_worker_with_a_warning(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report(device="mps"))
    folder = _pdf_folder(home, "a.pdf", "b.pdf", "c.pdf")

    code = run(make_run_config(folder, log_file=True, threads=2))

    assert code == int(ExitCode.SUCCESS)
    assert (
        "WARNING raw2md: engine workers: 1 of -t 2; Apple MPS runs one engine worker"
    ) in _log_text(home)


def test_files_that_load_no_engine_model_keep_one_worker(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = home / "in"
    folder.mkdir()
    (folder / "a.docx").write_bytes(b"PK\x03\x04 stub of a larger file")
    (folder / "b.docx").write_bytes(b"PK\x03\x04 stub")

    code = run(make_run_config(folder, log_file=True, threads=2))

    assert code == int(ExitCode.SUCCESS)
    log = _log_text(home)
    assert (
        "WARNING raw2md: engine workers: 1 of -t 2; a.docx did not load the "
        "engine model, so nothing measured worker 2"
    ) in log
    assert log.count("did not load the engine model") == 1


def test_out_of_gpu_memory_gives_the_file_to_a_new_worker(
    home: Path, fake_workers: None
) -> None:
    src = home / "oom.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.SUCCESS)
    assert (home / "oom.md").is_file()
    log = _log_text(home)
    assert (
        "[1/1] the conversion worker ran out of GPU memory on oom.pdf; the file "
        "goes back to the queue, a new engine worker takes it"
    ) in log
    first, second = _worker_pids(log, "oom.pdf")
    assert first != second


def test_a_second_out_of_memory_fails_the_file(home: Path, fake_workers: None) -> None:
    src = home / "oomalways.pdf"
    src.write_bytes(_PDF_STUB)

    code = run(make_run_config(src, log_file=True))

    assert code == int(ExitCode.CONVERSION_ERROR)
    log = _log_text(home)
    assert log.count("ran out of GPU memory on oomalways.pdf") == 1
    assert (
        "failed oomalways.pdf: fake conversion failed: oomalways.pdf: "
        "CUDA out of memory"
    ) in log


def test_a_failed_worker_of_two_leaves_the_run(
    home: Path,
    fake_workers: None,
    machine: None,
    queued_ahead: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REPORT_VARIABLE, fake_report())
    folder = _pdf_folder(home, "a.pdf", "exit.pdf", "next.pdf", "last.pdf")

    code = run(make_run_config(folder, log_file=True))

    assert code == int(ExitCode.PARTIAL_BATCH_ERROR)
    log = _log_text(home)
    assert "engine workers: 2 of auto" in log
    assert (
        "the conversion worker exited with code 3 on exit.pdf; the file goes "
        "back to the queue, engine workers: 1 to the end of the run"
    ) in log
    assert "failed exit.pdf: unexpected error" in log
    assert (folder / "next.md").is_file()
    assert (folder / "last.md").is_file()
    assert multiprocessing.active_children() == []


def test_a_file_that_fails_again_still_lowers_the_worker_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pool = ProcessPool(_fake_spec(tmp_path))
    drivers = [_Driver(1), _Driver(2), _Driver(3)]
    pool._drivers = list(drivers)
    job = _job(tmp_path / "again.pdf")
    pending = (1, job, lambda: contextlib.nullcontext(lambda phase: None))
    pool._retried.add(1)

    with caplog.at_level(logging.WARNING):
        retried = pool._requeue(drivers[1], pending, "the worker failed")

    assert not retried
    assert pool._drivers == [drivers[0], drivers[2]]
    assert drivers[1].retired
    assert not pool._pending
    assert (
        "the worker failed on again.pdf; the file fails, engine workers: 2 to "
        "the end of the run"
    ) in caplog.text


def test_terminate_stops_the_processes_of_the_worker(tmp_path: Path) -> None:
    src = tmp_path / "child.pdf"
    src.write_bytes(_PDF_STUB)
    worker = _Worker.start(_fake_spec(tmp_path), tmp_path / "engine-1.out")
    try:
        worker.jobs.put(_Task(_job(src)))
        deadline = time.monotonic() + 30
        while not child_marker(src).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        child = psutil.Process(int(child_marker(src).read_text(encoding="utf-8")))

        worker.terminate()

        child.wait(timeout=10)
        assert not child.is_running()
    finally:
        release_marker(src).touch()
        worker.stop()


# --- the worker side, in this process -------------------------------------------


class _SentEvents:
    def __init__(self) -> None:
        self.sent: list[object] = []

    def send(self, message: object) -> None:
        self.sent.append(message)


class _CountingProbe:
    def __init__(self) -> None:
        self.measures = 0

    def before_job(self) -> None:
        pass

    def measure(self) -> WorkerReport | None:
        self.measures += 1
        return WorkerReport("cpu", 1)


def _moments(events: _SentEvents) -> list[str]:
    return [message.moment for message in events.sent if isinstance(message, _Report)]


def _reporter(probe: _CountingProbe | None, events: _SentEvents) -> _Reporter:
    return _Reporter(probe, events)  # type: ignore[arg-type]  # a stand-in for the pipe


def test_the_worker_measures_at_the_first_ocr_progress_and_at_the_phase_end() -> None:
    events = _SentEvents()
    probe = _CountingProbe()
    reporter = _reporter(probe, events)

    reporter.phase_changed("layout 3/3", "detection 2/2")
    reporter.phase_changed("detection 2/2", "OCR 0/9")
    assert events.sent == []
    reporter.phase_changed("OCR 0/9", "OCR 1/9")
    assert _moments(events) == ["the first OCR progress"]
    reporter.phase_changed("OCR 1/9", "OCR 9/9")
    reporter.phase_changed("OCR 9/9", "tables")
    reporter.job_ended()
    # A later OCR phase and a later job measure nothing.
    reporter.phase_changed("tables", "OCR 1/4")
    reporter.phase_changed("OCR 4/4", "tables")
    reporter.job_ended()

    assert _moments(events) == [
        "the first OCR progress",
        "the end of the first OCR phase",
    ]
    assert probe.measures == 2


def test_a_job_that_ends_in_its_ocr_phase_takes_the_late_measure() -> None:
    events = _SentEvents()
    reporter = _reporter(_CountingProbe(), events)

    reporter.phase_changed("detection 2/2", "OCR 1/9")
    reporter.job_ended()
    reporter.job_ended()

    assert _moments(events) == [
        "the first OCR progress",
        "the end of the first OCR phase",
    ]


def test_an_ocr_phase_without_a_counter_is_measured_once_at_its_end() -> None:
    events = _SentEvents()
    reporter = _reporter(_CountingProbe(), events)

    reporter.phase_changed("layout 3/3", "OCR")
    assert events.sent == []
    reporter.phase_changed("OCR", "tables")
    reporter.job_ended()

    assert _moments(events) == ["the end of the first OCR phase"]


def test_a_job_without_ocr_is_measured_once_at_its_end() -> None:
    events = _SentEvents()
    reporter = _reporter(_CountingProbe(), events)

    reporter.phase_changed("detection 1/1", "layout 3/3")
    reporter.job_ended()
    reporter.phase_changed("layout 3/3", "OCR 1/9")
    reporter.job_ended()

    assert _moments(events) == ["the end of the job"]


def test_a_worker_without_a_probe_reports_nothing() -> None:
    events = _SentEvents()
    reporter = _reporter(None, events)

    reporter.phase_changed("OCR 0/9", "OCR 1/9")
    reporter.phase_changed("OCR 9/9", "tables")
    reporter.job_ended()

    assert events.sent == []


def test_out_of_memory_is_found_down_the_chain() -> None:
    outer = RuntimeError("the engine failed")
    outer.__cause__ = OutOfMemoryError("CUDA out of memory")

    assert _out_of_memory(outer)
    assert not _out_of_memory(RuntimeError("CUDA out of memory"))


def test_torch_threads_go_through_the_variable_before_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setenv("MKL_NUM_THREADS", "16")

    _set_torch_threads(None)
    assert "OMP_NUM_THREADS" not in os.environ
    _set_torch_threads(3)
    assert os.environ["OMP_NUM_THREADS"] == "3"
    assert os.environ["MKL_NUM_THREADS"] == "3"


def test_torch_threads_go_to_a_loaded_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    set_to: list[int] = []
    torch = types.SimpleNamespace(set_num_threads=set_to.append)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)

    _set_torch_threads(5)

    assert set_to == [5]
    assert "OMP_NUM_THREADS" not in os.environ


def _fail_page() -> None:
    raise ValueError("bad page")


def test_a_worker_record_carries_its_traceback_as_text() -> None:
    events = _SentEvents()
    logger = logging.getLogger("raw2md.test_worker_record")
    handler = _EventLogHandler(events, logging.DEBUG)  # type: ignore[arg-type]  # a stand-in for the pipe
    logger.addHandler(handler)
    try:
        try:
            _fail_page()
        except ValueError:
            logger.exception("the step %s failed", "layout")
    finally:
        logger.removeHandler(handler)

    (message,) = events.sent
    assert isinstance(message, _Log)
    record = pickle.loads(pickle.dumps(message)).record  # noqa: S301 -- bytes this test made
    assert record.getMessage() == "the step layout failed"
    assert record.exc_info is None
    assert "ValueError: bad page" in record.exc_text


class _OutOfMemoryEngine:
    def convert(self, source: Path, media_dir: Path, options: object) -> object:
        raise OutOfMemoryError("CUDA out of memory")


class _OneEngineRegistry:
    def select(self, source: Path) -> _OutOfMemoryEngine:
        return _OutOfMemoryEngine()


def test_an_out_of_memory_outside_a_conversion_error_frees_the_file(
    tmp_path: Path,
) -> None:
    events = _SentEvents()
    reporter = _reporter(_CountingProbe(), events)

    reply = _convert(
        _OneEngineRegistry(),  # type: ignore[arg-type]  # only select is called
        _job(tmp_path / "a.pdf"),
        events,  # type: ignore[arg-type]  # a stand-in for the pipe
        reporter,
    )

    assert reply == _OutOfMemory("OutOfMemoryError: CUDA out of memory")
    assert events.sent == []
