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
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import make_run_config
from worker_fakes import ASSEMBLED_PDF, fake_registry

from raw2md.exit_codes import ExitCode
from raw2md.llm import MediaPart
from raw2md.llm.base import Availability, Part, Provider
from raw2md.llm.inspection.common import InspectOperation
from raw2md.orchestrator import run
from raw2md.pipeline import Outcome, RunContext, process_file
from raw2md.queue import QueueItem
from raw2md.settings import ModelConfig
from raw2md.workers import ProcessPool, WorkerSpec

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
    assert "ERROR raw2md: failed fail.pdf: fake failure: fail.pdf" in _log_text(home)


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


class _RecordingProvider(Provider):
    """Answers every inspection request with no edits and keeps its parts."""

    def __init__(self) -> None:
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

    def available(self) -> Availability:
        return Availability(True)

    def generate(self, prompt: str, parts: Sequence[Part] = ()) -> str:
        self.parts.append(tuple(parts))
        return json.dumps({"edits": []})


def test_the_scratch_folder_outlives_the_conversion_in_the_worker(
    tmp_path: Path,
) -> None:
    # Inspection reads the pdf that the worker's djvu route left there.
    src = tmp_path / "a.djvu"
    src.write_bytes(b"AT&TFORM stub")
    temp_root = tmp_path / "tmp"
    config = make_run_config(src, llm_inspection="insp")
    provider = _RecordingProvider()
    pool = ProcessPool(
        WorkerSpec(
            config=config,
            temp_root=temp_root,
            recognition_batch_size=None,
            caption_labels=(),
            registry_factory=fake_registry,
        )
    )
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
