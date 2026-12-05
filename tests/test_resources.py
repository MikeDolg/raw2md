"""Tests for the rule that adds an engine worker and for the worker's measures.

The rule is pure: each limit gives its refusal with the numbers behind it.
The probe runs against a stand-in for torch, so no test needs a GPU.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from raw2md import resources
from raw2md.resources import (
    CPU,
    CUDA,
    MPS,
    EngineProbe,
    WorkerLimit,
    WorkerReport,
    describe,
    refusal_before_report,
    refusal_by_reports,
    torch_threads,
    unmeasured,
)

_GIB = 1024**3


def _cuda(peak: float, free: float, resident: float = 2) -> WorkerReport:
    return WorkerReport(
        CUDA,
        int(resident * _GIB),
        peak_vram=int(peak * _GIB),
        free_vram=int(free * _GIB),
    )


def test_an_asked_count_stops_the_adding_without_a_warning() -> None:
    refusal = refusal_before_report(2, WorkerLimit(2), cores=64)

    assert refusal is not None
    assert refusal.message == "engine workers: 2, as -t 2 asks"
    assert not refusal.warn


def test_max_threads_caps_auto_with_a_warning() -> None:
    refusal = refusal_before_report(2, WorkerLimit(None, max_threads=2), cores=64)

    assert refusal is not None
    assert refusal.message == (
        "engine workers: 2 of auto; settings.json caps raw2md-engine.max_threads at 2"
    )
    assert refusal.warn


def test_max_threads_does_not_cap_an_asked_count() -> None:
    assert refusal_before_report(2, WorkerLimit(4, max_threads=1), cores=64) is None


def test_each_worker_takes_two_cores() -> None:
    assert refusal_before_report(1, WorkerLimit(None), cores=4) is None
    refusal = refusal_before_report(2, WorkerLimit(None), cores=5)

    assert refusal is not None
    assert refusal.message == "engine workers: 2 of auto; worker 3 needs 6 cores"
    assert refusal.warn


def test_the_cores_are_described_with_their_source() -> None:
    cores = resources.ProcessCores(7, "cgroup quota")

    assert resources.describe_cores(cores) == "cores 7 (cgroup quota)"


def test_the_vram_must_hold_the_largest_peak_with_a_margin() -> None:
    limit = WorkerLimit(6)
    # The latest free VRAM already holds the second worker.
    reports = [_cuda(peak=8.5, free=30), _cuda(peak=8, free=10)]

    refusal = refusal_by_reports(2, limit, reports, available_ram=100 * _GIB)

    assert refusal is not None
    assert refusal.message == (
        "engine workers: 2 of -t 6; free VRAM 10.0 GB is under 1.2 x 8.5 GB, "
        "the peak of a worker"
    )
    assert refusal.warn
    roomy = [_cuda(peak=8.5, free=10.3)]
    assert refusal_by_reports(1, limit, roomy, available_ram=100 * _GIB) is None


def test_the_ram_must_hold_the_largest_worker_with_a_margin() -> None:
    reports = [_cuda(peak=1, free=20, resident=5)]

    refusal = refusal_by_reports(
        1, WorkerLimit(None), reports, available_ram=int(5.5 * _GIB)
    )

    assert refusal is not None
    assert refusal.message == (
        "engine workers: 1 of auto; available RAM 5.5 GB is under 1.2 x 5.0 GB, "
        "the memory of a worker"
    )


def test_a_cpu_worker_is_counted_by_ram_alone() -> None:
    reports = [WorkerReport(CPU, 3 * _GIB)]

    assert refusal_by_reports(1, WorkerLimit(None), reports, 4 * _GIB) is None
    assert refusal_by_reports(1, WorkerLimit(None), reports, 3 * _GIB) is not None


@pytest.mark.parametrize(("threads", "warn"), [(2, True), (None, False)])
def test_apple_mps_runs_one_worker(threads: int | None, warn: bool) -> None:
    reports = [WorkerReport(MPS, _GIB)]

    refusal = refusal_by_reports(1, WorkerLimit(threads), reports, 64 * _GIB)

    assert refusal is not None
    assert refusal.message.endswith("Apple MPS runs one engine worker")
    assert refusal.warn is warn


def test_a_worker_without_a_measure_names_the_file() -> None:
    refusal = unmeasured(1, WorkerLimit(2), "a.docx")

    assert refusal.message == (
        "engine workers: 1 of -t 2; a.docx did not load the engine model, so "
        "nothing measured worker 2"
    )
    assert refusal.warn


def test_the_log_line_of_an_added_worker_gives_the_measures() -> None:
    text = describe([_cuda(peak=8.5, free=30, resident=6)], 100 * _GIB)

    assert text == (
        "device cuda, free VRAM 30.0 GB, worker peak 8.5 GB, "
        "available RAM 100.0 GB, worker memory 6.0 GB"
    )


@pytest.mark.parametrize(
    ("cores", "workers", "threads"),
    [(16, 1, 16), (16, 3, 5), (8, 4, 2), (2, 2, 2), (1, 1, 1)],
)
def test_torch_threads_share_the_cores(cores: int, workers: int, threads: int) -> None:
    assert torch_threads(cores, workers) == threads


# --- the probe ----------------------------------------------------------------

_UUID = "41609ca4-0000-0000-0000-000000000000"


def _fake_torch(
    *, cuda: bool = True, mps: bool = False, free: int = 0
) -> SimpleNamespace:
    return SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: cuda,
            current_device=lambda: 0,
            max_memory_reserved=lambda index: 3 * _GIB,
            memory_reserved=lambda index: 2 * _GIB,
            get_device_properties=lambda index: SimpleNamespace(uuid=_UUID),
            mem_get_info=lambda index: (free, 4 * free),
        ),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: mps)),
    )


def _nvml(monkeypatch: pytest.MonkeyPatch, *frees: int) -> None:
    """NVML answers with each free VRAM in turn; none means no NVML."""
    answers = iter(frees)

    def free() -> dict[str, int]:
        value = next(answers, None)
        return {} if value is None else {f"GPU-{_UUID}": value}

    monkeypatch.setattr(resources, "_nvml_free", free)


def test_the_probe_measures_nothing_before_the_engine_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)

    assert EngineProbe(cuda=True).measure() is None


def test_the_peak_takes_the_vram_outside_the_torch_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    _nvml(monkeypatch, 10 * _GIB, 7 * _GIB)
    probe = EngineProbe(cuda=True)
    probe.before_job()
    monkeypatch.setitem(sys.modules, "torch", _fake_torch())

    report = probe.measure()

    # 10 GB free before torch, 7 GB now, 2 GB in the cache: 1 GB outside it.
    assert report is not None
    assert report.device == CUDA
    assert report.peak_vram == 4 * _GIB
    assert report.free_vram == 7 * _GIB
    assert report.resident > 0


def test_a_later_measure_keeps_the_vram_outside_the_cache_of_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    # Another worker takes 3 GB between the two measures.
    _nvml(monkeypatch, 10 * _GIB, 7 * _GIB, 4 * _GIB)
    probe = EngineProbe(cuda=True)
    probe.before_job()
    monkeypatch.setitem(sys.modules, "torch", _fake_torch())

    probe.measure()
    report = probe.measure()

    assert report is not None
    assert report.peak_vram == 4 * _GIB
    assert report.free_vram == 4 * _GIB


def test_without_nvml_the_probe_falls_back_to_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    _nvml(monkeypatch)
    probe = EngineProbe(cuda=True)
    probe.before_job()
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(free=5 * _GIB))

    report = probe.measure()

    assert report is not None
    assert report.peak_vram == 3 * _GIB
    assert report.free_vram == 5 * _GIB


@pytest.mark.parametrize(
    ("cuda_flag", "cuda", "mps", "device"),
    [(False, True, False, CPU), (True, False, True, MPS), (True, False, False, CPU)],
)
def test_the_probe_names_a_device_without_cuda(
    monkeypatch: pytest.MonkeyPatch,
    cuda_flag: bool,
    cuda: bool,
    mps: bool,
    device: str,
) -> None:
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(cuda=cuda, mps=mps))

    report = EngineProbe(cuda=cuda_flag).measure()

    assert report is not None
    assert report.device == device
    assert report.peak_vram is None


def test_nvml_absent_reads_as_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    assert resources._nvml_free() == {}


def test_the_probe_reads_no_vram_before_torch_on_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    _nvml(monkeypatch, 10 * _GIB)
    probe = EngineProbe(cuda=False)

    probe.before_job()

    # The answer stays unread: `--cuda off` never asks the card.
    assert resources._nvml_free() == {f"GPU-{_UUID}": 10 * _GIB}


def test_the_probe_names_the_card_of_its_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    _nvml(monkeypatch, 10 * _GIB, 7 * _GIB)
    probe = EngineProbe(cuda=True)
    probe.before_job()
    monkeypatch.setitem(sys.modules, "torch", _fake_torch())

    report = probe.measure()

    assert report is not None
    assert report.card == f"GPU-{_UUID}"


def test_the_free_vram_of_the_latest_report_is_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nvml(monkeypatch, 3 * _GIB)
    old = WorkerReport(CUDA, _GIB, 4 * _GIB, 9 * _GIB, card=f"GPU-{_UUID}")
    first = WorkerReport(CUDA, _GIB, 2 * _GIB, 9 * _GIB, card=f"GPU-{_UUID}")

    reports = resources.refreshed([first, old])

    assert [report.free_vram for report in reports] == [9 * _GIB, 3 * _GIB]
    assert reports[-1].peak_vram == 4 * _GIB


def test_a_report_without_a_card_or_an_answer_stays_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nvml(monkeypatch)
    nameless = WorkerReport(CUDA, _GIB, 4 * _GIB, 9 * _GIB)
    named = WorkerReport(CUDA, _GIB, 4 * _GIB, 9 * _GIB, card=f"GPU-{_UUID}")

    assert resources.refreshed([nameless]) == [nameless]
    assert resources.refreshed([named]) == [named]


def _cgroup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    limit: str,
    usage: str,
    cache: int = 0,
    membership: str = "0::/",
    parent_limit: str = "max",
) -> Path:
    """A v2 cgroup mount; the process sits in the folder `membership` names."""
    mount = tmp_path / "cgroup"
    path = membership.rsplit(":", maxsplit=1)[-1].strip("/")
    leaf = mount / path
    leaf.mkdir(parents=True)
    (leaf / "memory.max").write_text(limit, encoding="ascii")
    (leaf / "memory.current").write_text(usage, encoding="ascii")
    (leaf / "memory.stat").write_text(
        f"anon 1\ninactive_file {cache}\n", encoding="ascii"
    )
    if path:
        (mount / "memory.max").write_text(parent_limit, encoding="ascii")
        (mount / "memory.current").write_text(str(2 * _GIB), encoding="ascii")
    proc = tmp_path / "proc_cgroup"
    proc.write_text(f"{membership}\n", encoding="utf-8")
    layout = resources._CgroupLayout(
        str(mount), "memory.max", "memory.current", "inactive_file", ""
    )
    monkeypatch.setattr(resources, "_CGROUP_LAYOUTS", (layout,))
    monkeypatch.setattr(resources, "_PROC_CGROUP", str(proc))
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=64 * _GIB)
    )
    return mount


def test_a_container_limit_bounds_the_available_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cgroup(tmp_path, monkeypatch, limit=str(16 * _GIB), usage=str(10 * _GIB))

    assert resources.available_ram() == 6 * _GIB


def test_reclaimable_page_cache_is_not_counted_as_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cgroup(
        tmp_path,
        monkeypatch,
        limit=str(16 * _GIB),
        usage=str(10 * _GIB),
        cache=4 * _GIB,
    )

    assert resources.available_ram() == 10 * _GIB


def test_the_limit_is_read_in_the_cgroup_of_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cgroup(
        tmp_path,
        monkeypatch,
        limit=str(16 * _GIB),
        usage=str(10 * _GIB),
        membership="0::/job",
    )

    assert resources.available_ram() == 6 * _GIB


def test_the_tightest_limit_up_the_hierarchy_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cgroup(
        tmp_path,
        monkeypatch,
        limit="max",
        usage=str(10 * _GIB),
        membership="0::/job",
        parent_limit=str(8 * _GIB),
    )

    assert resources.available_ram() == 6 * _GIB


@pytest.mark.parametrize("limit", ["max", str(2**63 - 4096)])
def test_no_container_limit_leaves_the_host_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    _cgroup(tmp_path, monkeypatch, limit=limit, usage=str(10 * _GIB))

    assert resources.available_ram() == 64 * _GIB


def test_a_machine_without_cgroups_leaves_the_host_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = resources._CgroupLayout(
        str(tmp_path / "absent"), "memory.max", "memory.current", "inactive_file", ""
    )
    monkeypatch.setattr(resources, "_CGROUP_LAYOUTS", (layout,))
    monkeypatch.setattr(resources, "_PROC_CGROUP", str(tmp_path / "no-proc"))
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=64 * _GIB)
    )

    assert resources.available_ram() == 64 * _GIB


def _cpu_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    version: int = 2,
    membership: str = "0::/",
    files: dict[str, dict[str, str]],
    physical: int = 16,
    affinity: int | None = None,
) -> None:
    """A CPU cgroup mount; `files` maps a folder under it to its files."""
    mount = tmp_path / "cpu_cgroup"
    mount.mkdir()
    for folder, content in files.items():
        directory = mount / folder
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in content.items():
            (directory / name).write_text(text, encoding="ascii")
    proc = tmp_path / "proc_cpu"
    proc.write_text(f"{membership}\n", encoding="utf-8")
    quota = resources._quota_v2 if version == 2 else resources._quota_v1
    controllers = "" if version == 2 else "cpu"
    layout = resources._CpuLayout(str(mount), controllers, quota)
    monkeypatch.setattr(resources, "_CPU_LAYOUTS", (layout,))
    monkeypatch.setattr(resources, "_PROC_CGROUP", str(proc))
    monkeypatch.setattr(resources, "physical_cores", lambda: physical)
    monkeypatch.setattr(
        resources,
        "_affinity_cores",
        lambda: 0 if affinity is None else affinity,
    )


def test_a_machine_without_limits_has_its_physical_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": {}})

    assert resources.process_cores() == resources.ProcessCores(16, "physical cores")


def test_a_v2_quota_rounds_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": {"cpu.max": "765000 100000"}})

    assert resources.process_cores() == resources.ProcessCores(7, "cgroup quota")


def test_a_v1_quota_rounds_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(
        tmp_path,
        monkeypatch,
        version=1,
        membership="4:cpu,cpuacct:/",
        files={"": {"cpu.cfs_quota_us": "765000", "cpu.cfs_period_us": "100000"}},
    )

    assert resources.process_cores() == resources.ProcessCores(7, "cgroup quota")


def test_a_combined_v1_mount_without_the_cpu_alias_gives_its_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = tmp_path / "cpu,cpuacct"
    mount.mkdir()
    (mount / "cpu.cfs_quota_us").write_text("400000", encoding="ascii")
    (mount / "cpu.cfs_period_us").write_text("100000", encoding="ascii")
    proc = tmp_path / "proc_cpu"
    proc.write_text("4:cpu,cpuacct:/\n", encoding="utf-8")
    layouts = (
        resources._CpuLayout(str(tmp_path / "cpu"), "cpu", resources._quota_v1),
        resources._CpuLayout(str(mount), "cpu", resources._quota_v1),
    )
    monkeypatch.setattr(resources, "_CPU_LAYOUTS", layouts)
    monkeypatch.setattr(resources, "_PROC_CGROUP", str(proc))
    monkeypatch.setattr(resources, "physical_cores", lambda: 16)
    monkeypatch.setattr(resources, "_affinity_cores", lambda: 0)

    assert resources.process_cores() == resources.ProcessCores(4, "cgroup quota")


def test_a_quota_under_one_cpu_counts_one_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": {"cpu.max": "50000 100000"}})

    assert resources.process_cores() == resources.ProcessCores(1, "cgroup quota")


@pytest.mark.parametrize(
    "files",
    [
        {"cpu.max": "max 100000"},
        {"cpu.max": "garbage"},
        {"cpu.max": "100000 0"},
        {},
    ],
)
def test_no_readable_v2_quota_leaves_the_physical_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": files})

    assert resources.process_cores() == resources.ProcessCores(16, "physical cores")


def test_a_v1_quota_of_minus_one_leaves_the_physical_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(
        tmp_path,
        monkeypatch,
        version=1,
        membership="4:cpu,cpuacct:/",
        files={"": {"cpu.cfs_quota_us": "-1", "cpu.cfs_period_us": "100000"}},
    )

    assert resources.process_cores() == resources.ProcessCores(16, "physical cores")


def test_the_affinity_bounds_the_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": {}}, affinity=4)

    assert resources.process_cores() == resources.ProcessCores(4, "affinity")


def test_the_smaller_of_affinity_and_quota_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(
        tmp_path,
        monkeypatch,
        files={"": {"cpu.max": "300000 100000"}},
        affinity=4,
    )

    assert resources.process_cores() == resources.ProcessCores(3, "cgroup quota")


def test_a_tie_names_the_physical_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(tmp_path, monkeypatch, files={"": {}}, affinity=16)

    assert resources.process_cores() == resources.ProcessCores(16, "physical cores")


def test_a_nested_cgroup_tighter_than_its_parent_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(
        tmp_path,
        monkeypatch,
        membership="0::/job",
        files={"": {"cpu.max": "800000 100000"}, "job": {"cpu.max": "200000 100000"}},
    )

    assert resources.process_cores() == resources.ProcessCores(2, "cgroup quota")


def test_a_parent_quota_binds_a_nested_cgroup_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cpu_mount(
        tmp_path,
        monkeypatch,
        membership="0::/job",
        files={"": {"cpu.max": "600000 100000"}, "job": {"cpu.max": "max 100000"}},
    )

    assert resources.process_cores() == resources.ProcessCores(6, "cgroup quota")
