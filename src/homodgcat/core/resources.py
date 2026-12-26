from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_WORKERS_CAP, MAX_TEXT_WORKERS, MAX_DIALOGUE_WORKERS, MAX_TANTIVY_WORKERS = 16, 12, 4, 10
_GIB, _CGROUP_SENTINEL = 1024**3, 1 << 60


class _WindowsMemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("_pad", ctypes.c_uint64 * 6),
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


def read_cgroup_memory_limit(
    *,
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> int | None:
    v1 = cgroup_root / "memory"
    targets = [(cgroup_root, "", "memory.max"), (v1, "", "memory.limit_in_bytes")]
    with contextlib.suppress(OSError):
        for line in proc_cgroup_path.read_text(encoding="utf-8").splitlines():
            if len(p := line.split(":", 2)) == 3:
                if p[0] == "0" and not p[1]:
                    targets.append((cgroup_root, p[2], "memory.max"))
                elif "memory" in p[1].split(","):
                    targets.append((v1, p[2], "memory.limit_in_bytes"))
    limits: list[int] = []
    for root, rel, fn in targets:
        segs = [s for s in rel.strip("/").split("/") if s and s not in {".", ".."}]
        leaf = root.joinpath(*segs) if segs else root
        for d in (leaf, *leaf.parents[: len(segs)]):
            with contextlib.suppress(OSError):
                raw = (d / fn).read_text(encoding="utf-8").strip()
                if raw.isdigit() and 0 < (lim := int(raw)) < _CGROUP_SENTINEL:
                    limits.append(lim)
    return min(limits, default=None)


def detect_memory_bytes() -> int | None:
    total: int | None = None
    if sys.platform == "win32" and (windll := getattr(ctypes, "windll", None)) is not None:
        with contextlib.suppress(AttributeError, OSError):
            st = _WindowsMemoryStatusEx(dwLength=ctypes.sizeof(_WindowsMemoryStatusEx))
            if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) and st.ullTotalPhys > 0:
                total = int(st.ullTotalPhys)
    elif callable(sysconf := getattr(os, "sysconf", None)):
        with contextlib.suppress(OSError, ValueError):
            ps, pp = sysconf("SC_PAGE_SIZE"), sysconf("SC_PHYS_PAGES")
            if isinstance(ps, int) and isinstance(pp, int) and ps > 0 and pp > 0:
                total = ps * pp
    return min((v for v in (total, read_cgroup_memory_limit()) if v is not None), default=None)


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
    if (eff := workers) is not None and eff < 1:
        raise ValueError("workers must be >= 1")
    if eff is None:
        cpu = max(1, cpu_count if cpu_count is not None else (os.process_cpu_count() or 1))
        m = detect_memory_bytes() if memory_bytes is None and auto_detect_memory else memory_bytes
        cap = memory_worker_cap(m)
        eff = max(1, min(cpu, DEFAULT_WORKERS_CAP, *(() if cap is None else (cap,))))
    ov, dw = eff >= 3, 1 if eff < 6 else min(MAX_DIALOGUE_WORKERS, eff // 3)
    return BuildConcurrency(
        eff,
        min(3, eff),
        min(MAX_TEXT_WORKERS, max(1, eff - dw) if ov else eff),
        ov,
        dw,
        0 if eff == 1 else min(8, eff - 1),
        1 if eff == 1 else min(MAX_TANTIVY_WORKERS, eff),
        1 if eff <= 2 else (2 if eff <= 6 else 3),
        min(8, eff),
        min(16, eff),
    )
