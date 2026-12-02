"""Engine conversion in a worker process.

A worker runs the whole `Engine.convert` call of a file: raw2md-engine,
pandoc, or the djvu chain. It builds its own registry once, so its model
loads once per run. Jobs and replies are plain data; the reply to a job is
its result or its error. The worker's log records and engine phases travel
back while the job runs, and the main process logs and draws them itself.

The worker starts by `spawn` on every platform: a `fork` after CUDA has
started in the parent breaks CUDA in the child. An injected registry runs
in the main process instead, behind the same interface.
"""

from __future__ import annotations

import copy
import logging
import multiprocessing
import pickle
import queue
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from pathlib import Path
from typing import Protocol, TextIO

from raw2md.config import RunConfig
from raw2md.engines import (
    ConversionError,
    ConversionResult,
    ConvertOptions,
    EngineRegistry,
)
from raw2md.progress import capture_engine_output

# How often a wait checks that the other process is still alive, in seconds.
_POLL_SECONDS = 0.5

# How long a worker may take to finish its job and stop, in seconds.
_STOP_SECONDS = 5.0


@dataclass(frozen=True)
class WorkerSpec:
    """What a worker needs to build its engines; it crosses the process boundary.

    `registry_factory` must be a module-level function, so that the worker can
    import it. The main process builds its own registry from it too, for
    engine selection: both sides then agree on the engine of each format.
    """

    config: RunConfig
    temp_root: Path
    recognition_batch_size: int | None
    caption_labels: tuple[str, ...]
    registry_factory: Callable[[WorkerSpec], EngineRegistry]


@dataclass(frozen=True)
class ConversionJob:
    """One file to convert, with the `ConvertOptions` that are plain data."""

    source: Path
    media_dir: Path
    extract_media: bool
    mark_pages: bool
    scratch_dir: Path | None
    debug_dir: Path | None


class WorkerError(Exception):
    """A worker failed outside the engine's `ConversionError`.

    Either the engine raised another error, which the remote traceback in
    `__cause__` shows, or the worker process ended in the middle of a job.
    """


class _RemoteTracebackError(Exception):
    """The worker's traceback text, chained as the cause of a `WorkerError`."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text

    def __str__(self) -> str:
        return self.text


class ConversionPool(Protocol):
    """Converts one file at a time; `registry` selects the engine of a source."""

    @property
    def registry(self) -> EngineRegistry: ...

    def convert(
        self, job: ConversionJob, on_phase: Callable[[str], None]
    ) -> ConversionResult: ...

    def close(self) -> None: ...


class InlinePool:
    """Converts in the calling thread: the pool of an injected registry."""

    def __init__(
        self, registry: EngineRegistry, log_stream: TextIO | None = None
    ) -> None:
        self._registry = registry
        self._log_stream = log_stream

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    def convert(
        self, job: ConversionJob, on_phase: Callable[[str], None]
    ) -> ConversionResult:
        engine = self._registry.select(job.source)
        with capture_engine_output(self._log_stream):
            return engine.convert(job.source, job.media_dir, _options(job, on_phase))

    def close(self) -> None:
        pass


class ProcessPool:
    """Converts in one worker process, started at the first job.

    A worker that ends in the middle of a job fails that job with a
    `WorkerError`; the next job starts a new worker. `close` stops the worker.
    """

    def __init__(self, spec: WorkerSpec) -> None:
        self._spec = spec
        self._registry = spec.registry_factory(spec)
        self._worker: _Worker | None = None

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    def convert(
        self, job: ConversionJob, on_phase: Callable[[str], None]
    ) -> ConversionResult:
        if self._worker is None:
            self._worker = _Worker.start(self._spec)
        worker = self._worker
        worker.jobs.put(job)
        reply = worker.next_reply(on_phase)
        if reply is None:
            self._worker = None
            worker.stop()
            raise WorkerError(
                f"the conversion worker exited with code {worker.exitcode}"
            )
        if isinstance(reply, _Done):
            return reply.result
        if isinstance(reply, _Failed):
            raise ConversionError(reply.message)
        raise WorkerError(reply.summary) from _RemoteTracebackError(reply.traceback)

    def close(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._worker = None


def _options(job: ConversionJob, on_phase: Callable[[str], None]) -> ConvertOptions:
    return ConvertOptions(
        extract_media=job.extract_media,
        on_phase=on_phase,
        mark_pages=job.mark_pages,
        scratch_dir=job.scratch_dir,
        debug_dir=job.debug_dir,
    )


# --- messages from the worker ---------------------------------------------


@dataclass(frozen=True)
class _Phase:
    phase: str


@dataclass(frozen=True)
class _Log:
    record: logging.LogRecord


@dataclass(frozen=True)
class _Done:
    result: ConversionResult


@dataclass(frozen=True)
class _Failed:
    message: str


@dataclass(frozen=True)
class _Crashed:
    summary: str
    traceback: str


_Reply = _Done | _Failed | _Crashed
_Message = _Phase | _Log | _Reply


def _send(events: Queue[bytes], message: _Message) -> None:
    """Pickle in the calling thread, so that a failure raises here.

    The queue pickles in its feeder thread, where a failure loses the message
    and leaves the main process waiting for it.
    """
    events.put(pickle.dumps(message))


# --- the main-process side --------------------------------------------------


@dataclass
class _Worker:
    """A started worker process and its two queues.

    Each worker gets new queues: a process that dies inside `put` can leave
    the lock of its queue taken.
    """

    process: BaseProcess
    jobs: Queue[ConversionJob | None]
    events: Queue[bytes]

    @classmethod
    def start(cls, spec: WorkerSpec) -> _Worker:
        context = multiprocessing.get_context("spawn")
        jobs: Queue[ConversionJob | None] = context.Queue()
        events: Queue[bytes] = context.Queue()
        # Not a daemon: the engine starts processes of its own for a long pdf.
        process = context.Process(
            target=_worker_main,
            args=(spec, jobs, events),
            name="raw2md-worker",
        )
        process.start()
        return cls(process, jobs, events)

    @property
    def exitcode(self) -> int | None:
        return self.process.exitcode

    def next_reply(self, on_phase: Callable[[str], None]) -> _Reply | None:
        """Handle phases and log records until the reply; None if the worker died.

        Liveness is read before the wait: a worker found dead before an empty
        wait has nothing left in the queue.
        """
        while True:
            alive = self.process.is_alive()
            try:
                raw = self.events.get(timeout=_POLL_SECONDS)
            except queue.Empty:
                if alive:
                    continue
                return None
            message: _Message = pickle.loads(raw)  # noqa: S301 -- bytes from the worker this process started
            if isinstance(message, _Phase):
                on_phase(message.phase)
            elif isinstance(message, _Log):
                logging.getLogger(message.record.name).handle(message.record)
            else:
                return message

    def stop(self) -> None:
        """Ask the worker to stop, then terminate it if it does not."""
        if self.process.is_alive():
            self.jobs.put(None)
            self.process.join(_STOP_SECONDS)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join()
        # The stop request may stay unsent to a dead worker; it must not hold
        # the exit of this process.
        self.jobs.cancel_join_thread()
        self.jobs.close()
        self.events.close()


# --- the worker side --------------------------------------------------------


class _EventLogHandler(logging.Handler):
    """Sends each record of the worker to the main process as a `_Log` message.

    The record keeps its traceback as text in `exc_text`, so the main process
    formats it as its own: in the log file, not on the console.
    """

    def __init__(self, events: Queue[bytes]) -> None:
        super().__init__(logging.DEBUG)
        self._events = events

    def emit(self, record: logging.LogRecord) -> None:
        try:
            sent = copy.copy(record)
            sent.msg = record.getMessage()
            sent.args = None
            if record.exc_info:
                sent.exc_text = logging.Formatter().formatException(record.exc_info)
            sent.exc_info = None
            _send(self._events, _Log(sent))
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 -- Handler.emit must not raise
            self.handleError(record)


def _route_logging(events: Queue[bytes]) -> None:
    logger = logging.getLogger("raw2md")
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(_EventLogHandler(events))


def _worker_main(
    spec: WorkerSpec, jobs: Queue[ConversionJob | None], events: Queue[bytes]
) -> None:
    """The worker process: convert each job until the stop request."""
    _route_logging(events)
    registry = spec.registry_factory(spec)
    while True:
        job = _next_job(jobs)
        if job is None:
            return
        _send(events, _convert(registry, job, events))


def _next_job(jobs: Queue[ConversionJob | None]) -> ConversionJob | None:
    """The next job; None on the stop request or once the main process is gone.

    The worker holds both ends of its queues, so a dead main process never
    closes them: the worker checks its parent instead.
    """
    parent = multiprocessing.parent_process()
    while True:
        try:
            return jobs.get(timeout=_POLL_SECONDS)
        except queue.Empty:
            if parent is not None and not parent.is_alive():
                return None


def _convert(
    registry: EngineRegistry, job: ConversionJob, events: Queue[bytes]
) -> _Reply:
    """Convert one job; every failure becomes a reply to the main process."""
    last_phase: str | None = None

    def on_phase(phase: str) -> None:
        nonlocal last_phase
        if phase != last_phase:
            last_phase = phase
            _send(events, _Phase(phase))

    try:
        engine = registry.select(job.source)
        with capture_engine_output(None):
            result = engine.convert(job.source, job.media_dir, _options(job, on_phase))
    except ConversionError as exc:
        return _Failed(str(exc))
    except Exception as exc:  # noqa: BLE001 -- the worker boundary: the main process logs every failure
        return _Crashed(f"{type(exc).__name__}: {exc}", traceback.format_exc())
    return _Done(result)
