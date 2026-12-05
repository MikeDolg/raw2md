"""The resources of the engine workers, and the rule that adds a worker.

A worker measures itself once its engine model has run: the device, its peak
VRAM, the free VRAM of the card, and its resident memory. The main process
adds the next worker only while the measures leave a margin of 1.2 and half
the cores of the process cover one more worker; a worker that measured twice
counts its larger peak. Each refusal carries its numbers.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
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

# A worker counts two cores: the engine also renders pages and
# parses layout in one thread of its own.
_CORES_PER_WORKER = 2

_GIB = 1024**3

# The memory cgroup of a container, in the layouts of cgroup v2 and v1. v1
# reports an absent limit as a number near 2**63.
_PROC_CGROUP = "/proc/self/cgroup"
_CGROUP_UNLIMITED = 2**60


@dataclass(frozen=True)
class _CgroupLayout:
    mount: str
    limit: str
    usage: str
    # The reclaimable page cache in `memory.stat`, which `usage` counts.
    cache_key: str
    # How `/proc/self/cgroup` names the hierarchy: its controllers field.
    controllers: str


_CGROUP_LAYOUTS = (
    _CgroupLayout(
        "/sys/fs/cgroup", "memory.max", "memory.current", "inactive_file", ""
    ),
    _CgroupLayout(
        "/sys/fs/cgroup/memory",
        "memory.limit_in_bytes",
        "memory.usage_in_bytes",
        "total_inactive_file",
        "memory",
    ),
)


@dataclass(frozen=True)
class _CpuLayout:
    mount: str
    controllers: str
    read: Callable[[Path], float | None]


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
    card: str | None = None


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
    """A limit on worker `workers + 1` that needs no measure, or None.

    `cores` is the core count of the process; the caller names its source.
    """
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
            f"{_head(workers, limit)}; worker {workers + 1} needs {needed} cores"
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


def refreshed(reports: Sequence[WorkerReport]) -> list[WorkerReport]:
    """The reports with the free VRAM of the latest one read again.

    A report can be old when a file finally needs the next worker, and another
    process or the workers' own growth may have taken the card since.
    """
    latest = reports[-1]
    if latest.card is None:
        return list(reports)
    free = _nvml_free().get(latest.card)
    if free is None:
        return list(reports)
    return [*reports[:-1], replace(latest, free_vram=free)]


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


def describe_report(report: WorkerReport) -> str:
    """The measures of one report, for the log."""
    parts = [f"device {report.device}"]
    if report.peak_vram is not None:
        parts.append(f"peak VRAM {_gib(report.peak_vram)}")
    if report.free_vram is not None:
        parts.append(f"free VRAM {_gib(report.free_vram)}")
    parts.append(f"memory {_gib(report.resident)}")
    return ", ".join(parts)


def torch_threads(cores: int, workers: int) -> int:
    """The torch threads of each of `workers` workers: two, or fewer cores."""
    return max(min(2, cores), cores // workers)


def physical_cores() -> int:
    return psutil.cpu_count(logical=False) or os.cpu_count() or 1


@dataclass(frozen=True)
class ProcessCores:
    """The cores the process can use, and which limit set the count."""

    count: int
    source: str


def describe_cores(cores: ProcessCores) -> str:
    """The cores of the process and their source, for the log."""
    return f"cores {cores.count} ({cores.source})"


def process_cores() -> ProcessCores:
    """The smallest of the physical cores, the affinity, and the CPU quota.

    The quota rounds down to whole cores, with a minimum of 1: a thread count
    above the quota spends it before the period ends. A tie names the
    physical cores.
    """
    best = ProcessCores(physical_cores(), "physical cores")
    candidates = (
        ProcessCores(_affinity_cores(), "affinity"),
        ProcessCores(_quota_cores(), "cgroup quota"),
    )
    for candidate in candidates:
        if candidate.count > 0 and candidate.count < best.count:
            best = candidate
    return best


def _affinity_cores() -> int:
    """The cores the scheduler allows; 0 where the platform has no affinity."""
    getter = getattr(os, "sched_getaffinity", None)
    return 0 if getter is None else len(getter(0))


def _quota_cores() -> int:
    """The CPU quota of the tightest cgroup, rounded down; 0 without a quota."""
    for layout in _CPU_LAYOUTS:
        if not _cgroup_dir(layout.mount, layout.controllers).is_dir():
            continue
        quota = _layout_quota(layout)
        if quota is not None:
            return max(int(quota), 1)
    return 0


def _layout_quota(layout: _CpuLayout) -> float | None:
    """The smallest quota in CPUs from the cgroup of the process up to the mount."""
    mount = Path(layout.mount)
    directory = _cgroup_dir(layout.mount, layout.controllers)
    quota: float | None = None
    while True:
        found = layout.read(directory)
        if found is not None:
            quota = found if quota is None else min(quota, found)
        if directory == mount or mount not in directory.parents:
            return quota
        directory = directory.parent


def _read_ascii(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError:
        return None


def _quota_v2(directory: Path) -> float | None:
    text = _read_ascii(directory / "cpu.max")
    if text is None:
        return None
    quota, _, period = text.partition(" ")
    return _ratio(quota, period)


def _quota_v1(directory: Path) -> float | None:
    quota = _read_ascii(directory / "cpu.cfs_quota_us")
    period = _read_ascii(directory / "cpu.cfs_period_us")
    if quota is None or period is None:
        return None
    return _ratio(quota, period)


def _ratio(quota: str, period: str) -> float | None:
    """The CPUs of a quota and a period; None for `max`, `-1`, or garbage."""
    if not quota.isdigit() or not period.isdigit() or int(period) == 0:
        return None
    return int(quota) / int(period)


# The CPU quota in the same two layouts; `cpu` names the v1 hierarchy even
# where it is mounted as `cpu,cpuacct`, with or without the `cpu` alias.
_CPU_LAYOUTS = (
    _CpuLayout("/sys/fs/cgroup", "", _quota_v2),
    _CpuLayout("/sys/fs/cgroup/cpu", "cpu", _quota_v1),
    _CpuLayout("/sys/fs/cgroup/cpu,cpuacct", "cpu", _quota_v1),
)


def available_ram() -> int:
    """The free RAM, bounded by the headroom of a Linux container's cgroup."""
    host = int(psutil.virtual_memory().available)
    headroom = _cgroup_headroom()
    return host if headroom is None else min(host, headroom)


def _cgroup_headroom() -> int | None:
    """The room left in the tightest memory cgroup of the process; None if unlimited."""
    for layout in _CGROUP_LAYOUTS:
        if not _cgroup_dir(layout.mount, layout.controllers).is_dir():
            continue
        room = _layout_headroom(layout)
        if room is not None:
            return room
    return None


def _layout_headroom(layout: _CgroupLayout) -> int | None:
    """The smallest headroom from the cgroup of the process up to the mount."""
    mount = Path(layout.mount)
    directory = _cgroup_dir(layout.mount, layout.controllers)
    room: int | None = None
    while True:
        found = _directory_headroom(directory, layout)
        if found is not None:
            room = found if room is None else min(room, found)
        if directory == mount or mount not in directory.parents:
            return room
        directory = directory.parent


def _cgroup_dir(mount_path: str, wanted: str) -> Path:
    """The directory of the process's cgroup; the mount when `/proc` names none."""
    mount = Path(mount_path)
    try:
        lines = Path(_PROC_CGROUP).read_text(encoding="utf-8").splitlines()
    except OSError:
        return mount
    for line in lines:
        _, _, rest = line.partition(":")
        controllers, _, path = rest.partition(":")
        if controllers == wanted or wanted in controllers.split(","):
            candidate = mount / path.lstrip("/")
            return candidate if candidate.is_dir() else mount
    return mount


def _directory_headroom(directory: Path, layout: _CgroupLayout) -> int | None:
    """The limit less the usage without reclaimable cache; None without a limit."""
    try:
        limit_text = (directory / layout.limit).read_text(encoding="ascii").strip()
        usage_text = (directory / layout.usage).read_text(encoding="ascii").strip()
    except OSError:
        return None
    if not limit_text.isdigit() or not usage_text.isdigit():
        return None
    limit = int(limit_text)
    if limit >= _CGROUP_UNLIMITED:
        return None
    used = int(usage_text) - _reclaimable(directory / "memory.stat", layout.cache_key)
    return max(limit - used, 0)


def _reclaimable(stat_file: Path, key: str) -> int:
    try:
        lines = stat_file.read_text(encoding="ascii").splitlines()
    except OSError:
        return 0
    for line in lines:
        name, _, value = line.partition(" ")
        if name == key and value.isdigit():
            return int(value)
    return 0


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
        # Taken at the first measure: a later one would count the workers
        # that started since as this worker's context.
        self._outside: int | None = None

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
            return WorkerReport(
                CUDA, resident, peak_vram=peak, free_vram=free, card=uuid
            )
        if self._outside is None:
            self._outside = max(
                before - free - int(torch.cuda.memory_reserved(index)), 0
            )
        outside = self._outside
        return WorkerReport(
            CUDA, resident, peak_vram=peak + outside, free_vram=free, card=uuid
        )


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
