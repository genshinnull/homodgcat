from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, Self, override

from homodgcat.core.types import CloseableMixin
from homodgcat.sources import base


def run_git_text(
    repo_path: Path, args: Sequence[str], *, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class GitRepoSession(CloseableMixin):
    def __init__(self, repo_path: str | Path) -> None:
        self.repo_path = Path(repo_path)
        if not self.repo_path.is_dir():
            raise base.SourceError(f"Git repo does not exist: {self.repo_path}")
        self._proc: subprocess.Popen[bytes] | None = None
        self._closed = False

    def verify_commit(self, sha: str) -> str:
        return self.verify_commits((sha,))[sha]

    def verify_commits(self, shas: Sequence[str]) -> dict[str, str]:
        if not shas:
            return {}
        unique_shas = list(dict.fromkeys(shas))
        if any("\n" in ref or "\r" in ref for ref in unique_shas):
            raise base.SourceError(f"Invalid commit ref in {self.repo_path}")
        proc = run_git_text(
            self.repo_path,
            ("cat-file", "--batch-check=%(objectname) %(objecttype)"),
            input_text="".join(f"{ref}^{{commit}}\n" for ref in unique_shas),
        )
        lines = proc.stdout.splitlines()
        if proc.returncode != 0 or len(lines) != len(unique_shas):
            raise base.SourceError(
                f"verify_commits failed in {self.repo_path}: {proc.stderr.strip()}"
            )
        verified: dict[str, str] = {}
        for sha, line in zip(unique_shas, lines, strict=True):
            parts = line.split(" ")
            if len(parts) != 2 or parts[1] != "commit":
                raise base.SourceError(f"Invalid commit {sha!r} in {self.repo_path}: {line}")
            verified[sha] = parts[0]
        return verified

    def list_tree(
        self, commit_sha: str, tree_paths: Sequence[str] | None = base.PRIMARY_TREE_PATHS
    ) -> dict[str, str]:
        if tree_paths is not None and not tree_paths:
            return {}
        cmd = [
            "git",
            "-C",
            str(self.repo_path),
            "-c",
            "core.quotepath=false",
            "ls-tree",
            "-r",
            "-z",
            commit_sha,
            *(("--", *tree_paths) if tree_paths else ()),
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise base.SourceError(
                f"git ls-tree failed for {commit_sha} in {self.repo_path}: {err}"
            )
        blobs: dict[str, str] = {}
        for entry in proc.stdout.split(b"\0"):
            if (
                (tab := entry.find(b"\t")) != -1
                and len(meta := entry[:tab].split(b" ")) == 3
                and meta[1] == b"blob"
            ):
                raw = entry[tab + 1 :].decode("utf-8", errors="surrogateescape")
                blobs[base.normalize_rel_path(raw)] = meta[2].decode("ascii")
        return blobs

    def _fail(self, msg: str, exc: Exception | None = None) -> NoReturn:
        self._terminate()
        raise base.SourceError(msg) from exc

    def read_blobs(
        self,
        oids: Sequence[str],
        *,
        path_hints: Sequence[str] | None = None,
        chunk_size: int = 256,
    ) -> list[bytes]:
        if not oids:
            return []
        if chunk_size <= 0 or (path_hints is not None and len(path_hints) != len(oids)):
            raise ValueError("Invalid chunk_size or path_hints length")
        if self._closed:
            raise base.SourceError(f"GitRepoSession for {self.repo_path} is closed")
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                ["git", "-C", str(self.repo_path), "cat-file", "--batch"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=1024 * 1024,
            )
        proc = self._proc
        assert proc.stdin and proc.stdout
        blobs: list[bytes] = []
        for start in range(0, len(oids), chunk_size):
            chunk = oids[start : start + chunk_size]
            try:
                proc.stdin.write("".join(f"{oid}\n" for oid in chunk).encode("ascii"))
                proc.stdin.flush()
            except OSError as exc:
                self._fail(f"git cat-file write failed in {self.repo_path}: {exc}", exc)
            missing: tuple[str, str] | None = None
            for offset, oid in enumerate(chunk):
                hint = path_hints[start + offset] if path_hints is not None else ""
                try:
                    header = proc.stdout.readline()
                    parts = header.strip().split(b" ")
                    if not header:
                        self._fail(f"git cat-file EOF in {self.repo_path}")
                    if len(parts) == 2 and parts[1] == b"missing":
                        missing = missing or (oid, hint)
                        continue
                    if len(parts) != 3:
                        self._fail(f"Bad git cat-file header {header!r}")
                    size = int(parts[2])
                    data = proc.stdout.read(size)
                    if len(data) != size or proc.stdout.read(1) != b"\n":
                        self._fail(f"Bad git cat-file framing in {self.repo_path}")
                    blobs.append(data)
                except (OSError, ValueError) as exc:
                    self._fail(f"git cat-file error in {self.repo_path}: {exc}", exc)
            if missing:
                raise FileNotFoundError(
                    f"Git object {missing[0]} ({missing[1]}) missing in {self.repo_path}"
                )
        return blobs

    def _terminate(self) -> None:
        proc, self._proc = self._proc, None
        if not proc:
            return
        with contextlib.suppress(OSError):
            if proc.stdin:
                proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()

    @override
    def close(self) -> None:
        self._closed = True
        self._terminate()


class GitSnapshotReader(CloseableMixin):
    def __init__(
        self,
        repo_path: str | Path,
        commit_sha: str,
        *,
        tree_paths: Sequence[str] | None = base.PRIMARY_TREE_PATHS,
        session: GitRepoSession | None = None,
        verify: bool = True,
    ) -> None:
        self.repo_path = Path(repo_path)
        self._tree_paths = tuple(tree_paths) if tree_paths is not None else None
        self._owns_session = session is None
        self._session = session or GitRepoSession(self.repo_path)
        try:
            self.commit_sha = self._session.verify_commit(commit_sha) if verify else commit_sha
        except Exception:
            if self._owns_session:
                self._session.close()
            raise
        self._blobs: dict[str, str] | None = None
        self._sorted_files: tuple[str, ...] = ()

    def _ensure_index(self) -> dict[str, str]:
        if self._blobs is None:
            self._blobs = self._session.list_tree(self.commit_sha, self._tree_paths)
            self._sorted_files = tuple(sorted(self._blobs))
        return self._blobs

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        self._ensure_index()
        return base.filter_files_by_prefix(self._sorted_files, prefix)

    def has_file(self, path: str) -> bool:
        return base.normalize_rel_path(path) in self._ensure_index()

    def blob_oid(self, path: str) -> str | None:
        return self._ensure_index().get(base.normalize_rel_path(path))

    def read_bytes(self, path: str) -> bytes:
        return self.read_bytes_batch((path,))[0]

    def read_bytes_batch(self, paths: Sequence[str]) -> list[bytes]:
        if not paths:
            return []
        blob_index = self._ensure_index()
        norms, oids = [], []
        for path in paths:
            norm = base.normalize_rel_path(path)
            if (oid := blob_index.get(norm)) is None:
                raise FileNotFoundError(
                    f"File {norm!r} not found in {self.commit_sha} ({self.repo_path})"
                )
            norms.append(norm)
            oids.append(oid)
        return self._session.read_blobs(oids, path_hints=norms)

    def with_tree_paths(self, tree_paths: Sequence[str] | None) -> Self:
        return type(self)(
            self.repo_path,
            self.commit_sha,
            tree_paths=tree_paths,
            session=self._session,
            verify=False,
        )

    @override
    def close(self) -> None:
        if self._owns_session:
            self._session.close()
