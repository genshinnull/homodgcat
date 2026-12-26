from __future__ import annotations

import contextlib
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
_GIB: Final = 1024**3
_CGROUP_SENTINEL_BYTES: Final = 1 << 60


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


def _walk_cgroup_limits(mount_root: Path, rel_path: str, filename: str) -> list[int]:
    parts = [p for p in rel_path.strip("/").split("/") if p and p not in {".", ".."}]
    current = mount_root.joinpath(*parts) if parts else mount_root
    limits: list[int] = []
    while True:
        with contextlib.suppress(OSError):
            raw = (current / filename).read_text(encoding="utf-8").strip()
            if raw.isdigit() and 0 < (limit := int(raw)) < _CGROUP_SENTINEL_BYTES:
                limits.append(limit)
        if current in {mount_root, current.parent}:
            return limits
        current = current.parent


def read_cgroup_memory_limit(
    *,
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> int | None:
    targets: list[tuple[Path, str, str]] = [
        (cgroup_root, "", "memory.max"),
        (cgroup_root / "memory", "", "memory.limit_in_bytes"),
    ]
    with contextlib.suppress(OSError):
        for line in proc_cgroup_path.read_text(encoding="utf-8").splitlines():
            if len(parts := line.split(":", 2)) != 3:
                continue
            hid, ctrls, rel = parts
            if hid == "0" and not ctrls:
                targets.append((cgroup_root, rel, "memory.max"))
            elif "memory" in ctrls.split(","):
                targets.append((cgroup_root / "memory", rel, "memory.limit_in_bytes"))
    limits = [val for root, rel, fn in targets for val in _walk_cgroup_limits(root, rel, fn)]
    return min(limits) if limits else None


def detect_memory_bytes() -> int | None:
    total: int | None = None
    if sys.platform == "win32":
        if (windll := getattr(ctypes, "windll", None)) is not None:
            with contextlib.suppress(AttributeError, OSError):
                status = _WindowsMemoryStatusEx(dwLength=ctypes.sizeof(_WindowsMemoryStatusEx))
                if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    total = val if (val := int(status.ullTotalPhys)) > 0 else None
    elif callable(sysconf := getattr(os, "sysconf", None)):
        with contextlib.suppress(OSError, ValueError):
            ps, pp = sysconf("SC_PAGE_SIZE"), sysconf("SC_PHYS_PAGES")
            if isinstance(ps, int) and isinstance(pp, int) and ps > 0 and pp > 0:
                total = ps * pp
    if (cgroup_limit := read_cgroup_memory_limit()) is None:
        return total
    return min(total, cgroup_limit) if total is not None else cgroup_limit


def memory_worker_cap(memory_bytes: int | None) -> int | None:
    if memory_bytes is None or memory_bytes <= 0:
        return None
    return max(1, int(((memory_bytes / _GIB) * 0.68 - 4.0) / 1.5))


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
        cap = memory_worker_cap(mem)
        effective = max(1, min(cpu, DEFAULT_WORKERS_CAP, *(() if cap is None else (cap,))))
    else:
        effective = workers
    dialogue_overlap = effective >= 3
    dialogue_workers = 1 if effective < 6 else min(MAX_DIALOGUE_WORKERS, effective // 3)
    text_budget = max(1, effective - dialogue_workers) if dialogue_overlap else effective
    return BuildConcurrency(
        workers=effective,
        schema_workers=min(3, effective),
        text_workers=min(MAX_TEXT_WORKERS, text_budget),
        dialogue_overlap=dialogue_overlap,
        dialogue_workers=dialogue_workers,
        sqlite_threads=0 if effective == 1 else min(8, effective - 1),
        tantivy_workers=1 if effective == 1 else min(MAX_TANTIVY_WORKERS, effective),
        tantivy_threads=1 if effective <= 2 else (2 if effective <= 6 else 3),
        manifest_workers=min(8, effective),
        archive_workers=min(16, effective),
    )
