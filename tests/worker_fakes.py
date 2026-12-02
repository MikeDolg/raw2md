"""A registry factory for worker-process tests.

A spawned worker imports its registry factory by name, so the fake lives in
a module of its own, not in a test file. The fake engine acts by the stem of
the source: `fail` raises `ConversionError`, `crash` raises another error,
`exit` ends the worker process, `interrupt` gets Ctrl+C, and `slow` waits
for `<source>.release` up to a minute; any other stem converts. Each
conversion first leaves `<source>.started` next to its source, so a test
sees when it began.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from raw2md.engines import (
    ConversionError,
    ConversionResult,
    ConvertOptions,
    Engine,
    EngineRegistry,
)
from raw2md.header import ConversionMethod
from raw2md.workers import WorkerSpec

OK_BODY = "\n".join(["# Heading", "", "This is plain text for the check.", ""])

# The bytes of the pdf the fake djvu route leaves in its scratch folder.
ASSEMBLED_PDF = b"%PDF-assembled-by-the-worker"

_logger = logging.getLogger("raw2md")


class FakeEngine(Engine):
    def __init__(self, extensions: frozenset[str], method: ConversionMethod) -> None:
        self._extensions = extensions
        self._method = method

    @property
    def method(self) -> ConversionMethod:
        return self._method

    @property
    def extensions(self) -> frozenset[str]:
        return self._extensions

    def available(self) -> bool:
        return True

    def convert(
        self, source: Path, media_dir: Path, options: ConvertOptions
    ) -> ConversionResult:
        started_marker(source).touch()
        if options.on_phase is not None:
            options.on_phase("fake phase 1/2")
            options.on_phase("fake phase 1/2")
            options.on_phase("fake phase 2/2")
        _logger.info("fake engine read %s in process %d", source.name, os.getpid())
        if source.stem == "fail":
            raise ConversionError(f"fake failure: {source.name}")
        if source.stem == "crash":
            raise RuntimeError(f"fake crash: {source.name}")
        if source.stem == "exit":
            os._exit(3)
        if source.stem == "interrupt":
            raise KeyboardInterrupt
        if source.stem == "slow":
            deadline = time.monotonic() + 60
            while not release_marker(source).exists() and time.monotonic() < deadline:
                time.sleep(0.05)
        source_pdf = None
        if options.scratch_dir is not None:
            source_pdf = options.scratch_dir / "assembled.pdf"
            source_pdf.write_bytes(ASSEMBLED_PDF)
        return ConversionResult(body=OK_BODY, source_pdf=source_pdf)


def started_marker(source: Path) -> Path:
    return source.with_name(f"{source.name}.started")


def release_marker(source: Path) -> Path:
    return source.with_name(f"{source.name}.release")


def fake_registry(spec: WorkerSpec) -> EngineRegistry:
    return EngineRegistry(
        [
            FakeEngine(frozenset({"pdf"}), ConversionMethod.BUNDLED),
            FakeEngine(frozenset({"djvu"}), ConversionMethod.DJVU_BUNDLED),
        ]
    )
