from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Self

from homodgcat.core.types import CloseableMixin
from homodgcat.sources import base


class DirectorySnapshotReader(CloseableMixin):
    def __init__(
        self, root_path: str | Path, *, tree_paths: Sequence[str] | None = base.PRIMARY_TREE_PATHS
    ) -> None:
        self.root_path = Path(root_path)
        if not self.root_path.is_dir():
            raise base.SourceError(f"Directory snapshot path does not exist: {self.root_path}")
        self._tree_paths = tuple(tree_paths) if tree_paths is not None else None
        self._file_set: set[str] | None = None
        self._sorted_files: tuple[str, ...] = ()

    def _ensure_index(self) -> set[str]:
        if self._file_set is not None:
            return self._file_set
        collected: set[str] = set()
        targets = (
            [self.root_path]
            if self._tree_paths is None
            else [self.root_path / sub for sub in self._tree_paths]
        )
        for start in targets:
            if not start.exists():
                continue
            if start.is_file():
                if not start.name.startswith("."):
                    collected.add(
                        base.normalize_rel_path(start.relative_to(self.root_path).as_posix())
                    )
                continue
            for root, dirs, files in os.walk(start, followlinks=False):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                root_dir = Path(root)
                rel = root_dir.relative_to(self.root_path).as_posix()
                prefix = "" if rel == "." else f"{base.normalize_rel_path(rel)}/"
                collected.update(
                    f"{prefix}{name}"
                    for name in files
                    if not name.startswith(".") and (root_dir / name).is_file()
                )
        self._sorted_files, self._file_set = tuple(sorted(collected)), collected
        return collected

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        self._ensure_index()
        return base.filter_files_by_prefix(self._sorted_files, prefix)

    def has_file(self, path: str) -> bool:
        return base.normalize_rel_path(path) in self._ensure_index()

    def read_bytes(self, path: str) -> bytes:
        norm = base.normalize_rel_path(path)
        if norm not in self._ensure_index():
            raise FileNotFoundError(f"File {norm!r} not found in {self.root_path}")
        return (self.root_path / norm).read_bytes()

    def read_bytes_batch(self, paths: Sequence[str]) -> list[bytes]:
        return [self.read_bytes(fp) for fp in paths]

    def with_tree_paths(self, tree_paths: Sequence[str] | None) -> Self:
        return type(self)(self.root_path, tree_paths=tree_paths)
