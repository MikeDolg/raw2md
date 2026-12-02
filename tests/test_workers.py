"""Tests for the worker process that converts each file through its engine.

The fake registry of `worker_fakes` runs in a real spawned worker, as on a
user's machine; the in-process pool is covered by the orchestrator and
pipeline tests.
"""

from __future__ import annotations

import io
import json
import multiprocessing
import os
import re
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import make_run_config
from terminal_fakes import FakeTerminal, screen
from worker_fakes import ASSEMBLED_PDF, fake_registry, started_marker

from raw2md.cli import main
from raw2md.config import RunConfig
from raw2md.exit_codes import ExitCode
from raw2md.header import ResultStatus, from_yaml_block
from raw2md.llm import MediaPart
from raw2md.llm.base import Availability, Part, Provider
from raw2md.llm.inspection.common import InspectOperation
from raw2md.orchestrator import _process_all, run
from raw2md.paths import queue_file
from raw2md.pipeline import FileResult, Outcome, PreparedFile, RunContext, process_file
from raw2md.progress import RunProgress
from raw2md.queue import Queue, QueueItem
from raw2md.settings import ModelConfig
from raw2md.workers import ConversionJob, ProcessPool, WorkerSpec, _Worker

_PDF_STUB = b"%PDF-1.4 stub"


@pytest.fixture
def fake_workers(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spawn workers with the fake registry; the run folder goes under `home`."""
    monkeypatch.setattr("raw2md.orchestrator._worker_registry", fake_registry)
    root = home / "tmp"
    root.mkdir()
    monkeypatch.setattr("raw2md.orchestrator.select_temp_root", lambda: root)


def _log_text(home: Path) -> str:
    return (home / ".raw2md" / "logs" / "raw2md.log").read_text(encoding="utf-8")


def _worker_pid(log: str, name: str) -> int:
    match = re.search(rf"fake engine read {re.escape(name)} in process (\d+)", log)
    assert match is not None
    return int(match.group(1))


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
    assert 'in convert\n    raise RuntimeError(f"fake crash' in log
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
    assert "failed exit.pdf: unexpected error" in log
    assert "the conversion worker exited with code 3" in log
    assert multiprocessing.active_children() == []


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
    assert list(temp_root.iterdir()) == []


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
    assert "engine 1  a.pdf  fake phase 1/2" in output
    assert "llm       a.pdf  quality evaluation" in output
    assert "batch     [####################] 1/1" in output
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


def test_ctrl_c_in_the_worker_ends_it_without_a_traceback(tmp_path: Path) -> None:
    src = tmp_path / "interrupt.pdf"
    src.write_bytes(_PDF_STUB)
    worker = _Worker.start(_fake_spec(tmp_path))
    try:
        worker.jobs.put(
            ConversionJob(
                source=src,
                media_dir=tmp_path / "interrupt",
                extract_media=False,
                mark_pages=False,
                scratch_dir=None,
                debug_dir=None,
            )
        )
        assert worker.next_reply(lambda _phase: None) is None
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
