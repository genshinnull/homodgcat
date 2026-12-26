from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

PRIMARY_TREE_PATHS = ("TextMap", "Readable", "Subtitle", "ExcelBinOutput")
DIALOGUE_TREE_PATHS = tuple(
    f"BinOutput/{p}"
    for p in (
        "Talk",
        "Quest",
        "CodexQuest",
        "Cutscene",
        "InterAction",
        "Story",
        "Voice/Items",
        "Voice/Lut",
    )
)
SUPPLEMENTARY_READABLE_TREE_PATHS = ("CHS", "EN", "Readable")


class SourceError(RuntimeError):
    pass


def normalize_rel_path(path: str) -> str:
    norm = path.replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def filter_files_by_prefix(files: tuple[str, ...], prefix: str | None) -> tuple[str, ...]:
    if not prefix or not (clean := normalize_rel_path(prefix).rstrip("/")):
        return files
    pfx = f"{clean}/"
    return tuple(fp for fp in files if fp == clean or fp.startswith(pfx))


@runtime_checkable
class SnapshotReader(Protocol):
    def list_files(self, prefix: str | None = None) -> tuple[str, ...]: ...
    def has_file(self, path: str) -> bool: ...
    def read_bytes(self, path: str) -> bytes: ...
    def close(self) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None, /
    ) -> None: ...


@runtime_checkable
class _BatchSnapshotReader(Protocol):
    def read_bytes_batch(self, paths: Sequence[str]) -> list[bytes]: ...


class _ReadableReader(Protocol):
    def read_bytes(self, path: str) -> bytes: ...


def read_bytes_batch(reader: _ReadableReader, paths: Sequence[str]) -> list[bytes]:
    if not paths:
        return []
    if len(paths) == 1:
        return [reader.read_bytes(paths[0])]
    if isinstance(reader, _BatchSnapshotReader):
        return reader.read_bytes_batch(paths)
    return [reader.read_bytes(p) for p in paths]
