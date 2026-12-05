"""Engine conversion in worker processes.

A worker runs the whole `Engine.convert` call of a file: raw2md-engine,
pandoc, or the djvu chain. It builds its own registry once, so its model
loads once per run. Jobs and replies are plain data; the reply to a job is
its result or its error. The worker's log records, engine phases, and
measures travel back while the job runs, and the main process logs and
draws them itself. A pool takes jobs ahead and converts them while its
caller works on an earlier file; a thread of the main process drives each
worker, and the pool adds a worker while the measures allow one.

The worker starts by `spawn` on every platform: a `fork` after CUDA has
started in the parent breaks CUDA in the child. Its standard output and
error go to `engine-K.out` in the run folder, away from the progress block.
An injected registry runs in the main process instead, behind the same
interface.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import multiprocessing
import os
import pickle
import queue
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from multiprocessing.process import BaseProcess
from multiprocessing.queues import Queue
from pathlib import Path
from typing import Any, Protocol, TextIO

import psutil

from raw2md.config import RunConfig
from raw2md.engines import (
    ConversionError,
    ConversionResult,
    ConvertOptions,
    Engine,
    EngineRegistry,
)
from raw2md.logging_setup import RUN_RECORD
from raw2md.progress import (
    OCR_PHASE,
    capture_engine_output,
    phase_counter,
    phase_name,
)
from raw2md.resources import (
    Refusal,
    WorkerLimit,
    WorkerReport,
    available_ram,
    default_probe,
    describe,
    describe_cores,
    describe_report,
    process_cores,
    refreshed,
    refusal_before_report,
    refusal_by_reports,
    torch_threads,
    unmeasured,
)

# How often a wait checks that the other process is still alive, in seconds.
_POLL_SECONDS = 0.5

# How long a worker may take to finish its job and stop, in seconds.
_STOP_SECONDS = 5.0

# The end of the output of a worker that the log keeps when the worker dies.
_TAIL_LINES = 20
_TAIL_BYTES = 64 * 1024

_logger = logging.getLogger("raw2md")

# Opens the watch of one conversion in the thread that converts: it gets the
# engine phases and holds the logging context of the file.
Watch = Callable[[], AbstractContextManager[Callable[[str], None]]]


class WorkerProbe(Protocol):
    """Measures the worker it runs in; see `resources.EngineProbe`."""

    def before_job(self) -> None: ...

    def measure(self) -> WorkerReport | None: ...


@dataclass(frozen=True)
class WorkerSpec:
    """What a worker needs to build its engines; it crosses the process boundary.

    `registry_factory` and `probe_factory` must be module-level functions, so
    that the worker can import them. The main process builds its own registry
    from the factory too, for engine selection: both sides then agree on the
    engine of each format. `max_threads` is the ceiling of settings.json on
    the workers of `--threads auto`.
    """

    config: RunConfig
    temp_root: Path
    recognition_batch_size: int | None
    caption_labels: tuple[str, ...]
    registry_factory: Callable[[WorkerSpec], EngineRegistry]
    max_threads: int | None = None
    probe_factory: Callable[[WorkerSpec], WorkerProbe] = default_probe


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
    """Converts submitted jobs, each once a worker is free.

    `workers` is the number of jobs it converts while the caller works; 0
    converts only inside `wait`, in the order of submission. `registry`
    selects the engine of a source.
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


_Pending = tuple[int, ConversionJob, Watch]


@dataclass(eq=False)
class _Driver:
    """One worker slot: the thread of this process that feeds one worker."""

    number: int
    thread: threading.Thread | None = None
    worker: _Worker | None = None
    busy: bool = False
    reported: bool = False
    # The newest measure is the early one; the late one has not come.
    early_only: bool = False
    retired: bool = False


class ProcessPool:
    """Converts in worker processes, each driven by a thread of this process.

    The first worker starts at the first job. The pool adds one while a job
    waits, every worker is busy, and the newest worker's measures leave room
    for one more under the limit of the spec; the first limit met stops the
    adding for the run. A worker that runs out of GPU memory or ends in the
    middle of a job gives its job back to the queue once and leaves the run,
    or, alone, makes way for a new worker; the second failure of the job
    fails it. `close` lets the jobs in hand finish for a few seconds, then
    stops the workers and the processes they started.
    """

    def __init__(self, spec: WorkerSpec) -> None:
        self._spec = spec
        self._limit = WorkerLimit(spec.config.threads, spec.max_threads)
        self._registry = spec.registry_factory(spec)
        self._cores = process_cores()
        self._lock = threading.Condition()
        self._pending: deque[_Pending] = deque()
        self._ended: deque[Converted] = deque()
        # The live drivers, oldest first; `_started` keeps the retired ones too.
        self._drivers: list[_Driver] = []
        self._started: list[_Driver] = []
        self._reports: list[WorkerReport] = []
        self._retried: set[int] = set()
        self._most_workers = 0
        self._adding_stopped = False
        self._awaiting_report = False
        self._unmeasured_warned = False
        self._closing = False

    @property
    def registry(self) -> EngineRegistry:
        return self._registry

    @property
    def workers(self) -> int:
        with self._lock:
            return max(len(self._drivers), 1)

    def submit(self, ticket: int, job: ConversionJob, watch: Watch) -> None:
        with self._lock:
            self._pending.append((ticket, job, watch))
            if self._drivers:
                self._consider_adding()
            else:
                self._add_driver()
            self._lock.notify_all()

    def finished(self) -> list[Converted]:
        with self._lock:
            ended = list(self._ended)
            self._ended.clear()
        return ended

    def wait(self) -> Converted:
        with self._lock:
            while not self._ended:
                if not any(_alive(driver) for driver in self._drivers):
                    raise WorkerError("the conversion driver threads stopped")
                # A bounded wait: Ctrl+C reaches a thread blocked without a
                # timeout only once it wakes on Windows.
                self._lock.wait(_POLL_SECONDS)
            return self._ended.popleft()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            drivers = list(self._started)
            self._lock.notify_all()
        deadline = time.monotonic() + _STOP_SECONDS
        for driver in drivers:
            assert driver.thread is not None
            driver.thread.join(max(deadline - time.monotonic(), 0.0))
        for driver in drivers:
            # The driver may replace the worker meanwhile: read it once.
            worker = driver.worker
            if _alive(driver) and worker is not None:
                # The driver then finds the worker dead and ends the job.
                worker.terminate()
        for driver in drivers:
            assert driver.thread is not None
            driver.thread.join()

    def _add_driver(self) -> None:
        driver = _Driver(len(self._started) + 1)
        self._drivers.append(driver)
        self._started.append(driver)
        self._most_workers = max(self._most_workers, len(self._drivers))
        driver.thread = threading.Thread(
            target=self._drive,
            args=(driver,),
            name=f"raw2md-worker-driver-{driver.number}",
            daemon=True,
        )
        driver.thread.start()

    def _consider_adding(self) -> None:
        """Add a worker if a job waits for one and the limits allow it.

        Called under the lock, on each new job and on each measure.
        """
        if self._adding_stopped or self._closing:
            return
        idle = sum(not driver.busy for driver in self._drivers)
        if len(self._pending) <= idle:
            return
        workers = len(self._drivers)
        refusal = refusal_before_report(workers, self._limit, self._cores.count)
        if refusal is not None:
            self._stop_adding(refusal)
            return
        if not self._drivers[-1].reported:
            self._awaiting_report = True
            return
        ram = available_ram()
        reports = refreshed(self._reports)
        refusal = refusal_by_reports(workers, self._limit, reports, ram)
        if refusal is not None:
            if self._drivers[-1].early_only:
                # The cache of the pass may still hold the card: the late
                # measure of the worker decides.
                self._awaiting_report = True
                return
            self._stop_adding(refusal)
            return
        self._awaiting_report = False
        _logger.info(
            "engine workers: %d of %s; %s; %s",
            workers + 1,
            self._limit.asked,
            describe(reports, ram),
            describe_cores(self._cores),
            extra=RUN_RECORD,
        )
        self._add_driver()

    def _stop_adding(self, refusal: Refusal) -> None:
        self._adding_stopped = True
        self._awaiting_report = False
        level = logging.WARNING if refusal.warn else logging.INFO
        _logger.log(
            level,
            "%s; %s",
            refusal.message,
            describe_cores(self._cores),
            extra=RUN_RECORD,
        )

    def _drive(self, driver: _Driver) -> None:
        """Feed the worker one job at a time until `close` or its retirement."""
        try:
            while True:
                with self._lock:
                    while not (self._pending or self._closing or driver.retired):
                        self._lock.wait()
                    if self._closing or driver.retired:
                        return
                    ticket, job, watch = self._pending.popleft()
                    driver.busy = True
                try:
                    ended = self._convert(driver, ticket, job, watch)
                except Exception as exc:  # noqa: BLE001 -- the driver boundary: the caller raises it with its file
                    ended = Converted(ticket, error=exc)
                with self._lock:
                    driver.busy = False
                    if ended is not None:
                        self._ended.append(ended)
                    self._lock.notify_all()
        finally:
            if driver.worker is not None:
                driver.worker.stop()
                driver.worker = None

    def _convert(
        self, driver: _Driver, ticket: int, job: ConversionJob, watch: Watch
    ) -> Converted | None:
        """Convert one job; None when the job went back to the queue."""
        with watch() as on_phase:
            _log_start(self._registry, job)
            if driver.worker is None:
                driver.worker = _Worker.start(self._spec, self._output(driver))
            worker = driver.worker
            worker.jobs.put(_Task(job, self._torch_threads()))
            reply = worker.next_reply(
                on_phase, lambda report: self._on_report(driver, report)
            )
            self._after_job(driver, job)
            if isinstance(reply, _Done):
                _logger.info("converted %s", job.source.name)
                return Converted(ticket, result=reply.result)
            if reply is None or isinstance(reply, _OutOfMemory):
                # A fresh worker: the dead one is gone, the other may hold
                # memory it cannot give back.
                driver.worker = None
                worker.stop()
                if reply is None:
                    self._log_tail(worker)
                    cause = f"the conversion worker exited with code {worker.exitcode}"
                    error: Exception = WorkerError(cause)
                else:
                    cause = "the conversion worker ran out of GPU memory"
                    error = ConversionError(reply.message)
                if self._requeue(driver, (ticket, job, watch), cause):
                    return None
                return Converted(ticket, error=error)
        if isinstance(reply, _Failed):
            return Converted(ticket, error=ConversionError(reply.message))
        remote = WorkerError(reply.summary)
        remote.__cause__ = _RemoteTracebackError(reply.traceback)
        return Converted(ticket, error=remote)

    def _output(self, driver: _Driver) -> Path:
        """The file of the output of the worker of `driver`, its replacements too."""
        return self._spec.temp_root / f"engine-{driver.number}.out"

    def _log_tail(self, worker: _Worker) -> None:
        """Log the end of the output of a dead worker, unless `close` ended it."""
        with self._lock:
            if self._closing:
                return
        try:
            tail = _tail(worker.output)
        except OSError as exc:
            _logger.debug("could not read the output of the conversion worker: %s", exc)
            return
        if tail:
            _logger.debug(
                "the last output of the conversion worker in %s:\n%s",
                worker.output.name,
                "\n".join(tail),
            )

    def _torch_threads(self) -> int | None:
        """The torch threads of a job; None keeps the torch default.

        A run that has had one worker keeps the default unless the process has
        fewer cores than the machine: torch would count the machine's cores.
        """
        with self._lock:
            if self._most_workers <= 1 and self._cores.source == "physical cores":
                return None
            return torch_threads(self._cores.count, len(self._drivers))

    def _on_report(self, driver: _Driver, message: _Report) -> None:
        _logger.debug(
            "engine worker %d measured at %s: %s",
            driver.number,
            message.moment,
            describe_report(message.report),
        )
        with self._lock:
            driver.reported = True
            driver.early_only = message.moment == _AT_OCR_PROGRESS
            self._reports.append(message.report)
            self._consider_adding()
            self._lock.notify_all()

    def _after_job(self, driver: _Driver, job: ConversionJob) -> None:
        """Warn once if a job waited for a measure the newest worker never took.

        A job that ended after its early measure only leaves that measure final.
        """
        with self._lock:
            if driver.early_only:
                driver.early_only = False
                self._consider_adding()
            if (
                self._awaiting_report
                and not self._adding_stopped
                and not self._unmeasured_warned
                and not driver.reported
                and self._drivers
                and self._drivers[-1] is driver
            ):
                self._unmeasured_warned = True
                refusal = unmeasured(len(self._drivers), self._limit, job.source.name)
                _logger.warning(
                    "%s; %s",
                    refusal.message,
                    describe_cores(self._cores),
                    extra=RUN_RECORD,
                )

    def _requeue(self, driver: _Driver, pending: _Pending, cause: str) -> bool:
        """Give a failed job back to the queue once, with one worker fewer.

        A lone worker makes way for a new one. No worker is added afterwards.
        The worker count drops after any failure, also one that fails its file.
        """
        ticket, job, _ = pending
        with self._lock:
            if self._closing:
                return False
            retry = ticket not in self._retried
            if retry:
                self._retried.add(ticket)
                self._pending.appendleft(pending)
            self._adding_stopped = True
            self._awaiting_report = False
            reduced = len(self._drivers) > 1
            if reduced:
                driver.retired = True
                self._drivers.remove(driver)
                rest = f"engine workers: {len(self._drivers)} to the end of the run"
            else:
                rest = "a new engine worker takes it"
            self._lock.notify_all()
        if retry or reduced:
            fate = "the file goes back to the queue" if retry else "the file fails"
            _logger.warning("%s on %s; %s, %s", cause, job.source.name, fate, rest)
        return retry


def _alive(driver: _Driver) -> bool:
    return driver.thread is not None and driver.thread.is_alive()


def _tail(path: Path) -> list[str]:
    """The last non-blank lines of `path`; a progress redraw counts as a line."""
    with path.open("rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(max(size - _TAIL_BYTES, 0))
        text = file.read().decode("utf-8", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-_TAIL_LINES:]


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


# --- messages between the processes -----------------------------------------


@dataclass(frozen=True)
class _Task:
    """A job and the torch threads to run it with; None keeps the current."""

    job: ConversionJob
    torch_threads: int | None = None


@dataclass(frozen=True)
class _Phase:
    phase: str


@dataclass(frozen=True)
class _Log:
    record: logging.LogRecord


@dataclass(frozen=True)
class _Report:
    report: WorkerReport
    # When the worker measured: one of the `_AT_*` moments, for the log.
    moment: str


@dataclass(frozen=True)
class _Done:
    result: ConversionResult


@dataclass(frozen=True)
class _Failed:
    message: str


@dataclass(frozen=True)
class _OutOfMemory:
    message: str


@dataclass(frozen=True)
class _Crashed:
    summary: str
    traceback: str


_Reply = _Done | _Failed | _OutOfMemory | _Crashed
_Message = _Phase | _Log | _Report | _Reply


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
    jobs: Queue[_Task | None]
    events: _Pipe
    output: Path
    children: list[psutil.Process] = field(default_factory=list)

    @classmethod
    def start(cls, spec: WorkerSpec, output: Path) -> _Worker:
        """Start a worker whose standard output and error append to `output`."""
        context = multiprocessing.get_context("spawn")
        jobs: Queue[_Task | None] = context.Queue()
        events, worker_end = context.Pipe(duplex=False)
        # Not a daemon: the engine starts processes of its own for a long pdf.
        process = context.Process(
            target=_worker_main,
            args=(spec, jobs, worker_end, output),
            name="raw2md-worker",
        )
        process.start()
        # The worker holds the only writer from here on.
        worker_end.close()
        return cls(process, jobs, events, output)

    @property
    def exitcode(self) -> int | None:
        return self.process.exitcode

    def next_reply(
        self,
        on_phase: Callable[[str], None],
        on_report: Callable[[_Report], None],
    ) -> _Reply | None:
        """Handle the events until the reply; None if the worker died.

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
            elif isinstance(message, _Report):
                on_report(message)
            else:
                return message

    def terminate(self) -> None:
        """Terminate the worker and every process it started, such as `ddjvu`."""
        self._note_children()
        self.process.terminate()
        self._kill_children()

    def stop(self) -> None:
        """Ask the worker to stop, then terminate it if it does not."""
        self._note_children()
        if self.process.is_alive():
            self.jobs.put(None)
            self.process.join(_STOP_SECONDS)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join()
        self._kill_children()
        # The stop request may stay unsent to a dead worker; it must not hold
        # the exit of this process.
        self.jobs.cancel_join_thread()
        self.jobs.close()
        self.events.close()

    def _note_children(self) -> None:
        """List the processes of the worker while it lives to name them."""
        with contextlib.suppress(psutil.NoSuchProcess):
            self.children.extend(
                psutil.Process(self.process.pid).children(recursive=True)
            )

    def _kill_children(self) -> None:
        for child in self.children:
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
        self.children.clear()


# --- the worker side --------------------------------------------------------


class _EventLogHandler(logging.Handler):
    """Sends each record of the worker to the main process as a `_Log` message.

    The record keeps its traceback as text in `exc_text`, so the main process
    formats it as its own: in the log file, not on the console.
    """

    def __init__(self, events: _Events, level: int) -> None:
        super().__init__(level)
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


_AT_OCR_PROGRESS = "the first OCR progress"
_AT_OCR_END = "the end of the first OCR phase"
_AT_JOB_END = "the end of the job"


class _Reporter:
    """Sends the measures of the worker: an early one, then a late one.

    The early measure follows the first advance of the counter of the first
    OCR phase: the engine reserves the cache of that pass for the full batch
    at its start, so the pool can add a worker long before the phase ends.
    The late one follows the end of the phase, the peak of the engine. An OCR
    phase without a counter is measured once at its end, and a first job
    that ran the engine model without one at the end of the job. Without a
    probe the worker measures nothing.
    """

    def __init__(self, probe: WorkerProbe | None, events: _Events) -> None:
        self._probe = probe
        self._events = events
        self._early_sent = False
        self._done = probe is None

    def before_job(self) -> None:
        if not self._done and self._probe is not None:
            self._probe.before_job()

    def phase_changed(self, previous: str | None, phase: str) -> None:
        if self._done:
            return
        if phase_name(phase) == OCR_PHASE:
            counter = phase_counter(phase)
            if not self._early_sent and counter is not None and counter[0] > 0:
                self._send(_AT_OCR_PROGRESS, final=False)
        elif previous is not None and phase_name(previous) == OCR_PHASE:
            self._send(_AT_OCR_END, final=True)

    def job_ended(self) -> None:
        """Measure a job that ended inside or without its first OCR phase.

        The late measure belongs to the job of the early one, so a job that
        sent the early measure ends the measuring either way.
        """
        if self._done:
            return
        self._send(_AT_OCR_END if self._early_sent else _AT_JOB_END, final=True)
        if self._early_sent:
            self._done = True

    def _send(self, moment: str, *, final: bool) -> None:
        assert self._probe is not None
        report = self._probe.measure()
        if report is None:
            return
        self._events.send(_Report(report, moment))
        if final:
            self._done = True
        else:
            self._early_sent = True


def _route_logging(events: _Events) -> None:
    """Send the records of raw2md and the warnings of the rest to the main process.

    The warnings of Python and the records of other libraries reach the root
    logger, and the main process shows them above the progress block.
    """
    logger = logging.getLogger("raw2md")
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(_EventLogHandler(events, logging.DEBUG))
    root = logging.getLogger()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    root.setLevel(logging.WARNING)
    root.addHandler(_EventLogHandler(events, logging.WARNING))
    logging.captureWarnings(True)


def _redirect_output(path: Path) -> None:
    """Point the descriptors 1 and 2 of this process at `path`, and Python's streams.

    The worker shares the console of the run, and imports, native code, and
    the tools it starts write to it directly. A console stream of Windows
    writes to the console whatever its descriptor, so the streams are new.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        _logger.warning(
            "the output of the conversion worker stays on the console: %s", exc
        )
        return
    try:
        os.dup2(descriptor, 1)
        os.dup2(descriptor, 2)
    finally:
        os.close(descriptor)
    sys.stdout = _line_stream(1)
    sys.stderr = _line_stream(2)


def _line_stream(descriptor: int) -> TextIO:
    return open(
        descriptor,
        "w",
        encoding="utf-8",
        errors="backslashreplace",
        buffering=1,
        closefd=False,
    )


def _worker_main(
    spec: WorkerSpec, jobs: Queue[_Task | None], connection: _Pipe, output: Path
) -> None:
    """The worker process: convert each job until the stop request.

    Ctrl+C reaches the worker too, and the main process reports it: the
    worker ends without a traceback, and `subprocess.run` kills the tool it
    waited for. A main process that is gone closes the read end of the event
    pipe, so a write fails at once and the worker ends with its model. A run
    of one worker by `-t 1` measures nothing.
    """
    events = _Events(connection)
    try:
        _route_logging(events)
        _redirect_output(output)
        registry = spec.registry_factory(spec)
        probe = None if spec.config.threads == 1 else spec.probe_factory(spec)
        reporter = _Reporter(probe, events)
        while True:
            task = _next_task(jobs)
            if task is None:
                return
            _set_torch_threads(task.torch_threads)
            reporter.before_job()
            events.send(_convert(registry, task.job, events, reporter))
    except (KeyboardInterrupt, BrokenPipeError):
        return


def _next_task(jobs: Queue[_Task | None]) -> _Task | None:
    """The next task; None on the stop request or once the main process is gone.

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


def _set_torch_threads(threads: int | None) -> None:
    """Set the torch threads; before torch loads, through the variables it reads.

    An inherited `MKL_NUM_THREADS` outranks `OMP_NUM_THREADS` in an MKL build.
    """
    if threads is None:
        return
    torch: Any = sys.modules.get("torch")
    if torch is None:
        os.environ["OMP_NUM_THREADS"] = str(threads)
        os.environ["MKL_NUM_THREADS"] = str(threads)
    else:
        torch.set_num_threads(threads)


def _convert(
    registry: EngineRegistry, job: ConversionJob, events: _Events, reporter: _Reporter
) -> _Reply:
    """Convert one job; every failure becomes a reply to the main process."""
    last_phase: str | None = None

    def on_phase(phase: str) -> None:
        nonlocal last_phase
        if phase != last_phase:
            reporter.phase_changed(last_phase, phase)
            last_phase = phase
            events.send(_Phase(phase))

    try:
        engine = registry.select(job.source)
        # The streams of the worker are the file the crash tail reads.
        with capture_engine_output(sys.stderr):
            result = engine.convert(job.source, job.media_dir, _options(job, on_phase))
    except ConversionError as exc:
        if _out_of_memory(exc):
            return _OutOfMemory(str(exc))
        reporter.job_ended()
        return _Failed(str(exc))
    except Exception as exc:  # noqa: BLE001 -- the worker boundary: the main process logs every failure
        if _out_of_memory(exc):
            return _OutOfMemory(f"{type(exc).__name__}: {exc}")
        return _Crashed(f"{type(exc).__name__}: {exc}", traceback.format_exc())
    reporter.job_ended()
    return _Done(result)


def _out_of_memory(error: BaseException) -> bool:
    """Whether torch ran out of device memory anywhere in the chain of `error`.

    Matched by name, so that a worker without torch never imports it.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        kind = type(current)
        if kind.__name__ == "OutOfMemoryError" and kind.__module__.startswith("torch"):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False
