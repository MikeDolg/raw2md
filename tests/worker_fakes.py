"""A registry factory and a probe for worker-process tests.

A spawned worker imports its factories by name, so the fakes live in a
module of their own. The fake engine acts by the stem of the source: `fail`
raises `ConversionError`, `crash` another error, `exit` ends the worker,
`interrupt` gets Ctrl+C, `slow` waits up to a minute for `<source>.release`,
`child` does too after it starts a process and leaves its pid in
`<source>.child`, `oom` runs out of GPU memory on its first attempt and
`oomalways` on each; any other stem converts. Each conversion first leaves
`<source>.started`. The fake probe measures what `RAW2MD_FAKE_REPORT` holds
once a pdf or a djvu ran in the worker; a docx loads no engine model.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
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
from raw2md.resources import WorkerReport
from raw2md.workers import WorkerSpec

OK_BODY = "\n".join(["# Heading", "", "This is plain text for the check.", ""])

# The bytes of the pdf the fake djvu route leaves in its scratch folder.
ASSEMBLED_PDF = b"%PDF-assembled-by-the-worker"

REPORT_VARIABLE = "RAW2MD_FAKE_REPORT"

_logger = logging.getLogger("raw2md")

# Whether this worker ran its fake engine model.
_model_ran = False


class OutOfMemoryError(RuntimeError):
    """Stands for the error of torch, which the worker matches by name."""


OutOfMemoryError.__module__ = "torch.fake"


class FakeEngine(Engine):
    def __init__(
        self,
        extensions: frozenset[str],
        method: ConversionMethod,
        *,
        model: bool = True,
    ) -> None:
        self._extensions = extensions
        self._method = method
        self._model = model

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
        global _model_ran  # noqa: PLW0603 -- the state of the worker process
        _model_ran = _model_ran or self._model
        started_marker(source).touch()
        if options.on_phase is not None:
            options.on_phase("fake phase 1/2")
            options.on_phase("fake phase 1/2")
            options.on_phase("fake phase 2/2")
        _logger.info(
            "fake engine read %s in process %d, threads %s",
            source.name,
            os.getpid(),
            os.environ.get("OMP_NUM_THREADS"),
        )
        _act(source)
        source_pdf = None
        if options.scratch_dir is not None:
            source_pdf = options.scratch_dir / "assembled.pdf"
            source_pdf.write_bytes(ASSEMBLED_PDF)
        return ConversionResult(body=OK_BODY, source_pdf=source_pdf)


def _act(source: Path) -> None:
    stem = source.stem
    if stem == "fail":
        raise ConversionError(f"fake failure: {source.name}")
    if stem == "crash":
        raise RuntimeError(f"fake crash: {source.name}")
    if stem == "exit":
        os._exit(3)
    if stem == "interrupt":
        raise KeyboardInterrupt
    if stem == "oomalways" or (stem == "oom" and not _attempted_before(source)):
        _run_out_of_memory(source)
    if stem == "child":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        child_marker(source).write_text(str(child.pid), encoding="utf-8")
    if stem in ("slow", "child"):
        deadline = time.monotonic() + 60
        while not release_marker(source).exists() and time.monotonic() < deadline:
            time.sleep(0.05)


def _attempted_before(source: Path) -> bool:
    """False on the first call for `source`, True on each later one."""
    marker = source.with_name(f"{source.name}.attempted")
    if marker.exists():
        return True
    marker.touch()
    return False


def _run_out_of_memory(source: Path) -> None:
    cause = OutOfMemoryError("CUDA out of memory")
    raise ConversionError(f"fake conversion failed: {source.name}: {cause}") from cause


def started_marker(source: Path) -> Path:
    return source.with_name(f"{source.name}.started")


def release_marker(source: Path) -> Path:
    return source.with_name(f"{source.name}.release")


def child_marker(source: Path) -> Path:
    return source.with_name(f"{source.name}.child")


def fake_registry(spec: WorkerSpec) -> EngineRegistry:
    return EngineRegistry(
        [
            FakeEngine(frozenset({"pdf"}), ConversionMethod.BUNDLED),
            FakeEngine(frozenset({"djvu"}), ConversionMethod.DJVU_BUNDLED),
            FakeEngine(frozenset({"docx"}), ConversionMethod.PANDOC, model=False),
        ]
    )


class FakeProbe:
    def before_job(self) -> None:
        pass

    def measure(self) -> WorkerReport | None:
        raw = os.environ.get(REPORT_VARIABLE)
        if raw is None or not _model_ran:
            return None
        _logger.info("fake probe measured")
        return WorkerReport(**json.loads(raw))


def fake_probe(spec: WorkerSpec) -> FakeProbe:
    return FakeProbe()


def fake_report(
    device: str = "cpu",
    resident: int = 2**30,
    peak_vram: int | None = None,
    free_vram: int | None = None,
) -> str:
    """The value of `REPORT_VARIABLE` for one report, in bytes."""
    return json.dumps(
        {
            "device": device,
            "resident": resident,
            "peak_vram": peak_vram,
            "free_vram": free_vram,
        }
    )
