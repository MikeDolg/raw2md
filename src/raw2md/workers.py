"""Engine conversion in a worker process.

A worker runs the whole `Engine.convert` call of a file: raw2md-engine,
pandoc, or the djvu chain. It builds its own registry once, so its model
loads once per run. Jobs and replies are plain data; the reply to a job is
its result or its error. The worker's log records and engine phases travel
back while the job runs, and the main process logs and draws them itself.
A pool takes jobs ahead and converts them while its caller works on an
earlier file; a thread of the main process drives each worker.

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
import threading
import traceback
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager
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
    Engine,
    EngineRegistry,
)
from raw2md.progress import capture_engine_output

# How often a wait checks that the other process is still alive, in seconds.
_POLL_SECONDS = 0.5

# How long a worker may take to finish its job and stop, in seconds.
_STOP_SECONDS = 5.0

_logger = logging.getLogger("raw2md")

# Opens the watch of one conversion in the thread that converts: it gets the
# engine phases and holds the logging context of the file.
Watch = Callable[[], AbstractContextManager[Callable[[str], None]]]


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


@dataclass(frozen=True)
class Converted:
    """The end of one submitted job: its result, or the error to raise for it."""

    ticket: int
    result: ConversionResult | None = None
    error: Exception | None = None

    def unwrap(self) -> ConversionResult:
        """The result; the error of the job is raised here, in the caller."""
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


class ConversionPool(Protocol):
    """Converts submitted jobs in the order of submission.

    `workers` is the number of jobs it converts while the caller works; 0
    converts only inside `wait`. `registry` selects the engine of a source.
    """

    @property
    def registry(self) -> EngineRegistry: ...

    @property
    def workers(self) -> int: ...

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None: ...

    def finished(self) -> list[Converted]:
        """The jobs that ended since the last call, in the order they ended."""
        ...

    def wait(self) -> Converted:
        """Block until the next job ends; a submitted job must be open."""
        ...

    def close(self) -> None: ...


class InlinePool:
    """Converts in the calling thread, inside `wait`: the pool of a test registry."""

    def __init__(
        self, registry: EngineRegistry, log_stream: TextIO | None = None
    ) -> None:
        self._registry = registry
        self._log_stream = log_stream
        self._pending: deque[tuple[int, ConversionJob, Watch]] = deque()

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    @property
    def workers(self) -> int:
        return 0

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None:
        self._pending.append((ticket, job, watch))

    def finished(self) -> list[Converted]:
        return []

    def wait(self) -> Converted:
        ticket, job, watch = self._pending.popleft()
        with watch() as on_phase:
            try:
                engine = _log_start(self._registry, job)
                with capture_engine_output(self._log_stream):
                    result = engine.convert(
                        job.source, job.media_dir, _options(job, on_phase)
                    )
            except Exception as exc:  # noqa: BLE001 -- the caller raises it with its file
                return Converted(ticket, error=exc)
            _logger.info("converted %s", job.source.name)
        return Converted(ticket, result=result)

    def close(self) -> None:
        pass


class ProcessPool:
    """Converts in one worker process, which a thread of this process drives.

    The worker starts at the first job. A worker that ends in the middle of a
    job fails that job with a `WorkerError`; the next job starts a new worker.
    `close` lets the job in hand finish for a few seconds, then stops the
    worker. After Ctrl+C the worker has its own interrupt and ends at once.
    """

    def __init__(self, spec: WorkerSpec) -> None:
        self._spec = spec
        self._registry = spec.registry_factory(spec)
        self._worker: _Worker | None = None
        self._lock = threading.Condition()
        self._pending: deque[tuple[int, ConversionJob, Watch]] = deque()
        self._ended: deque[Converted] = deque()
        self._closing = False
        self._driver: threading.Thread | None = None

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    @property
    def workers(self) -> int:
        return 1

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None:
        with self._lock:
            self._pending.append((ticket, job, watch))
            self._lock.notify_all()
        if self._driver is None:
            self._driver = threading.Thread(
                target=self._drive, name="raw2md-worker-driver", daemon=True
            )
            self._driver.start()

    def finished(self) -> list[Converted]:
        with self._lock:
            ended = list(self._ended)
            self._ended.clear()
        return ended

    def wait(self) -> Converted:
        with self._lock:
            while not self._ended:
                if self._driver is None or not self._driver.is_alive():
                    raise WorkerError("the conversion driver thread stopped")
                # A bounded wait: Ctrl+C reaches a thread blocked without a
                # timeout only once it wakes on Windows.
                self._lock.wait(_POLL_SECONDS)
            return self._ended.popleft()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self._lock.notify_all()
        if self._driver is not None:
            self._driver.join(_STOP_SECONDS)
            # The driver may replace the worker meanwhile: read it once.
            worker = self._worker
            if self._driver.is_alive() and worker is not None:
                # The driver then finds the worker dead and ends the job.
                worker.process.terminate()
            self._driver.join()
            self._driver = None
        if self._worker is not None:
            self._worker.stop()
            self._worker = None

    def _drive(self) -> None:
        """Feed the worker one job at a time until `close`."""
        while True:
            with self._lock:
                while not self._pending and not self._closing:
                    self._lock.wait()
                if self._closing:
                    return
                ticket, job, watch = self._pending.popleft()
            try:
                ended = self._convert(ticket, job, watch)
            except Exception as exc:  # noqa: BLE001 -- the driver boundary: the caller raises it with its file
                ended = Converted(ticket, error=exc)
            with self._lock:
                self._ended.append(ended)
                self._lock.notify_all()

    def _convert(self, ticket: int, job: ConversionJob, watch: Watch) -> Converted:
        with watch() as on_phase:
            _log_start(self._registry, job)
            if self._worker is None:
                self._worker = _Worker.start(self._spec)
            worker = self._worker
            worker.jobs.put(job)
            reply = worker.next_reply(on_phase)
            if reply is None:
                self._worker = None
                worker.stop()
                return Converted(
                    ticket,
                    error=WorkerError(
                        f"the conversion worker exited with code {worker.exitcode}"
                    ),
                )
            if isinstance(reply, _Done):
                _logger.info("converted %s", job.source.name)
                return Converted(ticket, result=reply.result)
        if isinstance(reply, _Failed):
            return Converted(ticket, error=ConversionError(reply.message))
        error = WorkerError(reply.summary)
        error.__cause__ = _RemoteTracebackError(reply.traceback)
        return Converted(ticket, error=error)


def _log_start(registry: EngineRegistry, job: ConversionJob) -> Engine:
    """Log the start of a conversion; engine output stays out of the log."""
    engine = registry.select(job.source)
    _logger.info("converting %s via %s", job.source.name, engine.method.value)
    return engine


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


class _Pipe(Protocol):
    """The part of a pipe end that this module uses.

    A pipe end is a `Connection` on Linux and macOS and a `PipeConnection` on
    Windows, two types with no common public base.
    """

    def poll(self, timeout: float = ..., /) -> bool: ...

    def recv_bytes(self) -> bytes: ...

    def send_bytes(self, buf: bytes, /) -> None: ...

    def close(self) -> None: ...


class _Events:
    """The worker end of the event pipe, safe to write from any thread.

    A message is pickled in the calling thread, so that a failure raises
    there, and written whole under a lock. A dead reader raises
    `BrokenPipeError` at once: no feeder thread holds the exit of the worker.
    """

    def __init__(self, connection: _Pipe) -> None:
        self._connection = connection
        self._lock = threading.Lock()

    def send(self, message: _Message) -> None:
        data = pickle.dumps(message)
        with self._lock:
            self._connection.send_bytes(data)


# --- the main-process side --------------------------------------------------


@dataclass
class _Worker:
    """A started worker process, its job queue, and its event pipe.

    Each worker gets new ones: a process that dies inside `put` can leave the
    lock of a queue taken. Events come over a pipe whose only writer is the
    worker, so the death of the worker, even in the middle of a message, ends
    the pipe instead of leaving the reader waiting.
    """

    process: BaseProcess
    jobs: Queue[ConversionJob | None]
    events: _Pipe

    @classmethod
    def start(cls, spec: WorkerSpec) -> _Worker:
        context = multiprocessing.get_context("spawn")
        jobs: Queue[ConversionJob | None] = context.Queue()
        events, worker_end = context.Pipe(duplex=False)
        # Not a daemon: the engine starts processes of its own for a long pdf.
        process = context.Process(
            target=_worker_main,
            args=(spec, jobs, worker_end),
            name="raw2md-worker",
        )
        process.start()
        # The worker holds the only writer from here on.
        worker_end.close()
        return cls(process, jobs, events)

    @property
    def exitcode(self) -> int | None:
        return self.process.exitcode

    def next_reply(self, on_phase: Callable[[str], None]) -> _Reply | None:
        """Handle phases and log records until the reply; None if the worker died.

        Liveness is read before the wait: a worker found dead before an empty
        wait has nothing left in the pipe. A worker that died inside a message
        ends the pipe, which reads as end of file.
        """
        while True:
            alive = self.process.is_alive()
            try:
                if not self.events.poll(_POLL_SECONDS):
                    if alive:
                        continue
                    return None
                raw = self.events.recv_bytes()
            except (EOFError, OSError):
                # A truncated message reads as OSError on POSIX.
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

    def __init__(self, events: _Events) -> None:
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
            self._events.send(_Log(sent))
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 -- Handler.emit must not raise
            self.handleError(record)


def _route_logging(events: _Events) -> None:
    logger = logging.getLogger("raw2md")
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(_EventLogHandler(events))


def _worker_main(
    spec: WorkerSpec, jobs: Queue[ConversionJob | None], connection: _Pipe
) -> None:
    """The worker process: convert each job until the stop request.

    Ctrl+C reaches the worker too, and the main process reports it: the
    worker ends without a traceback, and `subprocess.run` kills the tool it
    waited for. A main process that is gone closes the read end of the event
    pipe, so a write fails at once and the worker ends with its model.
    """
    events = _Events(connection)
    try:
        _route_logging(events)
        registry = spec.registry_factory(spec)
        while True:
            job = _next_job(jobs)
            if job is None:
                return
            events.send(_convert(registry, job, events))
    except (KeyboardInterrupt, BrokenPipeError):
        return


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


def _convert(registry: EngineRegistry, job: ConversionJob, events: _Events) -> _Reply:
    """Convert one job; every failure becomes a reply to the main process."""
    last_phase: str | None = None

    def on_phase(phase: str) -> None:
        nonlocal last_phase
        if phase != last_phase:
            last_phase = phase
            events.send(_Phase(phase))

    try:
        engine = registry.select(job.source)
        with capture_engine_output(None):
            result = engine.convert(job.source, job.media_dir, _options(job, on_phase))
    except ConversionError as exc:
        return _Failed(str(exc))
    except Exception as exc:  # noqa: BLE001 -- the worker boundary: the main process logs every failure
        return _Crashed(f"{type(exc).__name__}: {exc}", traceback.format_exc())
    return _Done(result)
