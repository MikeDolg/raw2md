"""The resources of the engine workers, and the rule that adds a worker.

A worker measures itself once its engine model has run: the device, its peak
VRAM, the free VRAM of the card, and its resident memory. The main process
adds the next worker only while the measures leave a margin of 1.2 and half
the physical cores cover one more worker. Each refusal carries its numbers.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import psutil

from raw2md.header import DEFAULT_ENGINE

if TYPE_CHECKING:
    from raw2md.workers import WorkerSpec

CUDA = "cuda"
MPS = "mps"
CPU = "cpu"

# A measure must leave this margin for the next worker: one file can peak
# above the first one.
_MARGIN = 1.2

# A worker counts two physical cores: the engine also renders pages and
# parses layout in one thread of its own.
_CORES_PER_WORKER = 2

_GIB = 1024**3

# The NVML of the driver answers for the whole card and needs no CUDA context.
_NVML_LIBRARY = {"win32": "nvml.dll", "linux": "libnvidia-ml.so.1"}
_NVML_SUCCESS = 0
_NVML_UUID_SIZE = 96


@dataclass(frozen=True)
class WorkerReport:
    """The measures of one worker, in bytes; the VRAM fields only on CUDA."""

    device: str
    resident: int
    peak_vram: int | None = None
    free_vram: int | None = None


@dataclass(frozen=True)
class WorkerLimit:
    """The cap on engine workers: `threads` from `-t N` (None for `auto`).

    `max_threads` is the ceiling of settings.json, which binds only `auto`.
    """

    threads: int | None
    max_threads: int | None = None

    @property
    def asked(self) -> str:
        return "auto" if self.threads is None else f"-t {self.threads}"


@dataclass(frozen=True)
class Refusal:
    """Why no next worker starts; `warn` False for a limit the user set."""

    message: str
    warn: bool = True


def refusal_before_report(
    workers: int, limit: WorkerLimit, cores: int
) -> Refusal | None:
    """A limit on worker `workers + 1` that needs no measure, or None."""
    if limit.threads is not None and workers >= limit.threads:
        return Refusal(f"engine workers: {workers}, as {limit.asked} asks", warn=False)
    if (
        limit.threads is None
        and limit.max_threads is not None
        and workers >= limit.max_threads
    ):
        return Refusal(
            f"engine workers: {workers} of auto; settings.json caps "
            f"{DEFAULT_ENGINE}.max_threads at {limit.max_threads}"
        )
    needed = (workers + 1) * _CORES_PER_WORKER
    if needed > cores:
        return Refusal(
            f"{_head(workers, limit)}; worker {workers + 1} needs {needed} physical "
            f"cores, the machine has {cores}"
        )
    return None


def refusal_by_reports(
    workers: int,
    limit: WorkerLimit,
    reports: Sequence[WorkerReport],
    available_ram: int,
) -> Refusal | None:
    """A limit on worker `workers + 1` from the measures, or None.

    The free VRAM is the latest measure: it already holds every worker. The
    peak and the memory are the largest of any worker.
    """
    latest = reports[-1]
    if latest.device == MPS:
        return Refusal(
            f"{_head(workers, limit)}; Apple MPS runs one engine worker",
            warn=limit.threads is not None and limit.threads > 1,
        )
    if latest.device == CUDA:
        peaks = [report.peak_vram for report in reports if report.peak_vram]
        if peaks and latest.free_vram is not None:
            peak = max(peaks)
            if latest.free_vram < _MARGIN * peak:
                return Refusal(
                    f"{_head(workers, limit)}; free VRAM {_gib(latest.free_vram)} "
                    f"is under {_MARGIN} x {_gib(peak)}, the peak of a worker"
                )
    resident = max(report.resident for report in reports)
    if available_ram < _MARGIN * resident:
        return Refusal(
            f"{_head(workers, limit)}; available RAM {_gib(available_ram)} is "
            f"under {_MARGIN} x {_gib(resident)}, the memory of a worker"
        )
    return None


def unmeasured(workers: int, limit: WorkerLimit, name: str) -> Refusal:
    """The limit of a worker whose files never loaded the engine model."""
    return Refusal(
        f"{_head(workers, limit)}; {name} did not load the engine model, so "
        f"nothing measured worker {workers + 1}"
    )


def describe(reports: Sequence[WorkerReport], available: int) -> str:
    """The measures behind an added worker, for the log."""
    latest = reports[-1]
    parts = [f"device {latest.device}"]
    peaks = [report.peak_vram for report in reports if report.peak_vram]
    if peaks and latest.free_vram is not None:
        parts.append(f"free VRAM {_gib(latest.free_vram)}")
        parts.append(f"worker peak {_gib(max(peaks))}")
    parts.append(f"available RAM {_gib(available)}")
    resident = max(report.resident for report in reports)
    parts.append(f"worker memory {_gib(resident)}")
    return ", ".join(parts)


def torch_threads(cores: int, workers: int) -> int:
    """The torch threads of each of `workers` workers."""
    return max(2, cores // workers)


def physical_cores() -> int:
    return psutil.cpu_count(logical=False) or os.cpu_count() or 1


def available_ram() -> int:
    return int(psutil.virtual_memory().available)


def _head(workers: int, limit: WorkerLimit) -> str:
    return f"engine workers: {workers} of {limit.asked}"


def _gib(size: int) -> str:
    return f"{size / _GIB:.1f} GB"


# --- the worker side --------------------------------------------------------


class EngineProbe:
    """Measures the worker it runs in, once the engine model has run.

    The engine imports torch only to load its model, so a worker without torch
    has nothing to measure. The VRAM outside the torch cache, the CUDA context
    above all, is the drop of the free VRAM since before torch, less the
    cache. The free VRAM comes from NVML, which counts every process on the
    card; torch on a Windows display driver sees its own process only.
    """

    def __init__(self, cuda: bool) -> None:
        self._cuda = cuda
        self._free_before: dict[str, int] = {}

    def before_job(self) -> None:
        """Take the free VRAM while torch, and so its context, is not loaded."""
        if self._cuda and "torch" not in sys.modules:
            self._free_before = _nvml_free()

    def measure(self) -> WorkerReport | None:
        torch: Any = sys.modules.get("torch")
        if torch is None:
            return None
        resident = int(psutil.Process().memory_info().rss)
        if not self._cuda:
            return WorkerReport(CPU, resident)
        if not torch.cuda.is_available():
            device = MPS if torch.backends.mps.is_available() else CPU
            return WorkerReport(device, resident)
        index = torch.cuda.current_device()
        peak = int(torch.cuda.max_memory_reserved(index))
        uuid = f"GPU-{torch.cuda.get_device_properties(index).uuid}"
        free = _nvml_free().get(uuid)
        before = self._free_before.get(uuid)
        if free is None or before is None:
            free = int(torch.cuda.mem_get_info(index)[0])
            return WorkerReport(CUDA, resident, peak_vram=peak, free_vram=free)
        outside = max(before - free - int(torch.cuda.memory_reserved(index)), 0)
        return WorkerReport(CUDA, resident, peak_vram=peak + outside, free_vram=free)


def default_probe(spec: WorkerSpec) -> EngineProbe:
    return EngineProbe(spec.config.cuda)


class _NvmlMemory(ctypes.Structure):
    _fields_ = (
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    )


def _nvml_free() -> dict[str, int]:
    """The free VRAM of each NVIDIA card by its UUID; empty without NVML."""
    name = _NVML_LIBRARY.get(sys.platform)
    if name is None:
        return {}
    try:
        nvml = ctypes.CDLL(name)
    except OSError:
        return {}
    if nvml.nvmlInit_v2() != _NVML_SUCCESS:
        return {}
    try:
        return _nvml_cards(nvml)
    finally:
        nvml.nvmlShutdown()


def _nvml_cards(nvml: ctypes.CDLL) -> dict[str, int]:
    count = ctypes.c_uint()
    if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != _NVML_SUCCESS:
        return {}
    free: dict[str, int] = {}
    for index in range(count.value):
        handle = ctypes.c_void_p()
        uuid = ctypes.create_string_buffer(_NVML_UUID_SIZE)
        memory = _NvmlMemory()
        if (
            nvml.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle))
            == _NVML_SUCCESS
            and nvml.nvmlDeviceGetUUID(handle, uuid, _NVML_UUID_SIZE) == _NVML_SUCCESS
            and nvml.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory))
            == _NVML_SUCCESS
        ):
            free[uuid.value.decode("ascii")] = int(memory.free)
    return free
