from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

DEFAULT_WORKERS_CAP: Final = 16
DEFAULT_TEXT_WORKERS_CAP: Final = 12
MAX_TEXT_WORKERS: Final = 12
MAX_DIALOGUE_WORKERS: Final = 4
MAX_TANTIVY_WORKERS: Final = 10
_GIB: Final = 1024 * 1024 * 1024
_CGROUP_SENTINEL_BYTES: Final = 1 << 60
_MEMORY_BUDGET_RATIO: Final = 0.68
_PARALLEL_BASE_GIB: Final = 4.0
_PER_WORKER_GIB: Final = 1.5
_PROC_SELF_CGROUP: Final = Path("/proc/self/cgroup")
_CGROUP_ROOT: Final = Path("/sys/fs/cgroup")


class _WindowsMemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


@dataclass(frozen=True, slots=True)
class BuildConcurrency:
    workers: int
    schema_workers: int
    text_workers: int
    dialogue_overlap: bool
    dialogue_workers: int
    sqlite_threads: int
    tantivy_workers: int
    tantivy_threads: int
    manifest_workers: int
    archive_workers: int


def _parse_cgroup_limit_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw.isdigit():
        return None
    limit = int(raw)
    return limit if 0 < limit < _CGROUP_SENTINEL_BYTES else None


def _walk_cgroup_limits(mount_root: Path, rel_path: str, filename: str) -> list[int]:
    rel_parts = [
        part for part in rel_path.strip("/").split("/") if part and part not in {".", ".."}
    ]
    current = mount_root.joinpath(*rel_parts) if rel_parts else mount_root
    limits: list[int] = []
    while True:
        if (limit := _parse_cgroup_limit_file(current / filename)) is not None:
            limits.append(limit)
        if current in {mount_root, current.parent}:
            break
        current = current.parent
    return limits


def read_cgroup_memory_limit(
    *, proc_cgroup_path: Path = _PROC_SELF_CGROUP, cgroup_root: Path = _CGROUP_ROOT
) -> int | None:
    limits: list[int] = []
    try:
        proc_lines = proc_cgroup_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        proc_lines = []

    if proc_lines:
        for line in proc_lines:
            parts = line.split(":", 2)
            if len(parts) != 3:
                continue
            hierarchy_id, controllers, rel_path = parts
            if hierarchy_id == "0" and controllers == "":
                limits.extend(_walk_cgroup_limits(cgroup_root, rel_path, "memory.max"))
            elif "memory" in controllers.split(","):
                limits.extend(
                    _walk_cgroup_limits(cgroup_root / "memory", rel_path, "memory.limit_in_bytes")
                )

    for fallback in (cgroup_root / "memory.max", cgroup_root / "memory" / "memory.limit_in_bytes"):
        if (limit := _parse_cgroup_limit_file(fallback)) is not None:
            limits.append(limit)

    return min(limits) if limits else None


def _detect_windows_memory_bytes() -> int | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        status = _WindowsMemoryStatusEx()
        status.dwLength = ctypes.sizeof(_WindowsMemoryStatusEx)
        if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total = int(status.ullTotalPhys)
            return total if total > 0 else None
    except AttributeError, OSError:
        return None
    return None


def detect_memory_bytes() -> int | None:
    total: int | None = None
    if sys.platform == "win32":
        total = _detect_windows_memory_bytes()
    else:
        sysconf = getattr(os, "sysconf", None)
        if callable(sysconf):
            try:
                page_size = sysconf("SC_PAGE_SIZE")
                phys_pages = sysconf("SC_PHYS_PAGES")
                if (
                    isinstance(page_size, int)
                    and isinstance(phys_pages, int)
                    and page_size > 0
                    and phys_pages > 0
                ):
                    total = page_size * phys_pages
            except OSError, ValueError:
                total = None
    cgroup_limit = read_cgroup_memory_limit()
    if cgroup_limit is not None:
        return min(total, cgroup_limit) if total is not None else cgroup_limit
    return total


def memory_worker_cap(memory_bytes: int | None) -> int | None:
    if memory_bytes is None or memory_bytes <= 0:
        return None
    budget_gib = (memory_bytes / _GIB) * _MEMORY_BUDGET_RATIO
    return max(1, int((budget_gib - _PARALLEL_BASE_GIB) / _PER_WORKER_GIB))


def resolve_build_concurrency(
    workers: int | None = None,
    *,
    cpu_count: int | None = None,
    memory_bytes: int | None = None,
    auto_detect_memory: bool = True,
) -> BuildConcurrency:
    if workers is not None and workers < 1:
        raise ValueError("workers must be >= 1")
    if workers is None:
        cpu = max(1, cpu_count if cpu_count is not None else (os.process_cpu_count() or 1))
        mem = (
            memory_bytes
            if memory_bytes is not None
            else (detect_memory_bytes() if auto_detect_memory else None)
        )
        mem_cap = memory_worker_cap(mem)
        effective = min(cpu, DEFAULT_WORKERS_CAP)
        if mem_cap is not None:
            effective = min(effective, mem_cap)
        effective = max(1, effective)
    else:
        effective = workers

    dialogue_overlap = effective >= 3
    dialogue_workers = 1 if effective < 6 else min(MAX_DIALOGUE_WORKERS, effective // 3)
    text_budget = max(1, effective - dialogue_workers) if dialogue_overlap else effective
    tantivy_threads = 1 if effective <= 2 else (2 if effective <= 6 else 3)

    return BuildConcurrency(
        workers=effective,
        schema_workers=min(3, effective),
        text_workers=min(MAX_TEXT_WORKERS, text_budget),
        dialogue_overlap=dialogue_overlap,
        dialogue_workers=dialogue_workers,
        sqlite_threads=0 if effective == 1 else min(8, effective - 1),
        tantivy_workers=1 if effective == 1 else min(MAX_TANTIVY_WORKERS, effective),
        tantivy_threads=tantivy_threads,
        manifest_workers=min(8, effective),
        archive_workers=min(16, effective),
    )
