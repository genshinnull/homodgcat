from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, Self, override

from homodgcat.core.types import CloseableMixin
from homodgcat.sources import base

_CAT_CMD = ("-c", "core.deltaBaseCacheLimit=512m", "cat-file", "--batch-command", "--buffer")


def _git(repo: Path, *args: str) -> list[str]:
    return ["git", "-C", str(repo), *args]


def run_git_text(
    repo_path: Path, args: Sequence[str], *, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _git(repo_path, *args),
        input=input_text,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def batch_tree_object_sizes(
    repo_path: Path, commit_shas: Sequence[str], tree_name: str
) -> list[int]:
    if not commit_shas:
        return []
    inp = "".join(f"{sha}:{tree_name}\n" for sha in commit_shas)
    proc = run_git_text(repo_path, ("cat-file", "--batch-check=%(objectsize)"), input_text=inp)
    if proc.returncode != 0 or len(lines := proc.stdout.splitlines()) != len(commit_shas):
        return [0] * len(commit_shas)
    return [int(ln) if ln.isdigit() else 0 for ln in lines]


def _fast_norm(raw_bytes: bytes) -> str:
    s = raw_bytes.decode("utf-8", errors="surrogateescape")
    return s if ("\\" not in s and not s.startswith(("/", "./"))) else base.normalize_rel_path(s)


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
        if not (uniq := list(dict.fromkeys(shas))):
            return {}
        if any("\n" in r or "\r" in r for r in uniq):
            raise base.SourceError(f"Invalid commit ref in {self.repo_path}")
        args = ("cat-file", "--batch-check=%(objectname) %(objecttype)")
        proc = run_git_text(
            self.repo_path, args, input_text="".join(f"{r}^{{commit}}\n" for r in uniq)
        )
        if proc.returncode != 0 or len(lines := proc.stdout.splitlines()) != len(uniq):
            msg = f"verify_commits failed in {self.repo_path}: {proc.stderr.strip()}"
            raise base.SourceError(msg)
        out: dict[str, str] = {}
        for sha, ln in zip(uniq, lines, strict=True):
            if len(p := ln.split(" ")) != 2 or p[1] != "commit":
                raise base.SourceError(f"Invalid commit {sha!r} in {self.repo_path}: {ln}")
            out[sha] = p[0]
        return out

    def _ls_tree(self, sha: str, paths: Sequence[str] | None, *, sizes: bool) -> list[bytes]:
        if paths is not None and not paths:
            return []
        flags = ("-r", "-l", "-z") if sizes else ("-r", "-z")
        tail = ("--", *paths) if paths else ()
        cmd = _git(self.repo_path, "-c", "core.quotepath=false", "ls-tree", *flags, sha, *tail)
        proc = subprocess.run(cmd, capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise base.SourceError(f"git ls-tree failed for {sha} in {self.repo_path}: {err}")
        return proc.stdout.split(b"\0")

    def list_tree(
        self, commit_sha: str, tree_paths: Sequence[str] | None = base.PRIMARY_TREE_PATHS
    ) -> dict[str, str]:
        blobs: dict[str, str] = {}
        for e in self._ls_tree(commit_sha, tree_paths, sizes=False):
            if len(e) > 53 and e[52] == 9 and e[7:12] == b"blob ":
                blobs[_fast_norm(e[53:])] = e[12:52].decode("ascii")
            elif (
                (t := e.find(b"\t")) != -1 and len(m := e[:t].split(b" ")) == 3 and m[1] == b"blob"
            ):
                blobs[_fast_norm(e[t + 1 :])] = m[2].decode("ascii")
        return blobs

    def list_tree_sizes(
        self, commit_sha: str, tree_paths: Sequence[str] | None = base.PRIMARY_TREE_PATHS
    ) -> dict[str, int]:
        return {
            _fast_norm(e[t + 1 :]): int(m[3])
            for e in self._ls_tree(commit_sha, tree_paths, sizes=True)
            if (t := e.find(b"\t")) != -1
            and len(m := e[:t].split()) == 4
            and m[1] == b"blob"
            and m[3].isdigit()
        }

    def _fail(self, msg: str, exc: Exception | None = None) -> NoReturn:
        self._terminate()
        raise base.SourceError(msg) from exc

    def _read_unique_blobs(
        self, oids: Sequence[str], hints: Sequence[str] | None, chunk_size: int
    ) -> list[bytes]:
        if (proc := self._proc) is None or proc.poll() is not None:
            p = subprocess.PIPE
            proc = self._proc = subprocess.Popen(
                _git(self.repo_path, *_CAT_CMD), stdin=p, stdout=p, stderr=p, bufsize=1 << 20
            )
        assert proc.stdin and proc.stdout
        w, flush = proc.stdin.write, proc.stdin.flush
        rl, rd = proc.stdout.readline, proc.stdout.read
        blobs, bad_frame = list[bytes](), f"Bad git cat-file framing in {self.repo_path}"
        append = blobs.append
        for start in range(0, len(oids), chunk_size):
            chunk = oids[start : start + chunk_size]
            missing: tuple[str, str] | None = None
            try:
                w(("".join(f"contents {o}\n" for o in chunk) + "flush\n").encode("ascii"))
                flush()
                for off, oid in enumerate(chunk):
                    if not (hdr := rl()):
                        self._fail(f"git cat-file EOF in {self.repo_path}")
                    parts = hdr.strip().split(b" ")
                    if len(parts) == 2 and parts[1] == b"missing":
                        missing = missing or (oid, hints[start + off] if hints is not None else "")
                        continue
                    if len(parts) != 3:
                        self._fail(f"Bad git cat-file header {hdr!r}")
                    size = int(parts[2])
                    if size <= 8192:
                        framed = rd(size + 1)
                        if len(framed) != size + 1 or framed[-1] != 10:
                            self._fail(bad_frame)
                        append(framed[:-1])
                    else:
                        data = rd(size)
                        if len(data) != size or rd(1) != b"\n":
                            self._fail(bad_frame)
                        append(data)
            except (OSError, ValueError) as exc:
                self._fail(f"git cat-file error in {self.repo_path}: {exc}", exc)
            if missing:
                msg = f"Git object {missing[0]} ({missing[1]}) missing in {self.repo_path}"
                raise FileNotFoundError(msg)
        return blobs

    def read_blobs(
        self, oids: Sequence[str], *, path_hints: Sequence[str] | None = None, chunk_size: int = 256
    ) -> list[bytes]:
        if not oids:
            return []
        if chunk_size <= 0 or (path_hints is not None and len(path_hints) != len(oids)):
            raise ValueError("Invalid chunk_size or path_hints length")
        if self._closed:
            raise base.SourceError(f"GitRepoSession for {self.repo_path} is closed")
        u_oids = list(dict.fromkeys(oids))
        if len(u_oids) == len(oids):
            return self._read_unique_blobs(u_oids, path_hints, chunk_size)
        first = {o: i for i, o in reversed(list(enumerate(oids)))}
        u_hints = [path_hints[first[o]] for o in u_oids] if path_hints is not None else None
        by_oid = dict(
            zip(u_oids, self._read_unique_blobs(u_oids, u_hints, chunk_size), strict=True)
        )
        return [by_oid[oid] for oid in oids]

    def _terminate(self) -> None:
        if not (proc := self._proc):
            return
        self._proc = None
        if proc.stdin:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        for s in (proc.stdout, proc.stderr):
            if s:
                s.close()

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
        self._owns_session, self._session = (
            session is None,
            session or GitRepoSession(self.repo_path),
        )
        self._blobs: dict[str, str] | None = None
        self._sorted_files: tuple[str, ...] = ()
        try:
            self.commit_sha = self._session.verify_commit(commit_sha) if verify else commit_sha
        except Exception:
            self.close()
            raise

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

    def blob_sizes(self, prefix: str | None = None) -> dict[str, int]:
        tp = (prefix,) if prefix else self._tree_paths
        return self._session.list_tree_sizes(self.commit_sha, tp)

    def read_bytes(self, path: str) -> bytes:
        return self.read_bytes_batch((path,))[0]

    def read_bytes_batch(self, paths: Sequence[str]) -> list[bytes]:
        if not paths:
            return []
        blobs, norms = self._ensure_index(), [base.normalize_rel_path(p) for p in paths]
        if (miss := next((n for n in norms if n not in blobs), None)) is not None:
            msg = f"File {miss!r} not found in {self.commit_sha} ({self.repo_path})"
            raise FileNotFoundError(msg)
        return self._session.read_blobs([blobs[n] for n in norms], path_hints=norms)

    def with_tree_paths(self, tree_paths: Sequence[str] | None) -> Self:
        s = self
        return type(s)(
            s.repo_path, s.commit_sha, tree_paths=tree_paths, session=s._session, verify=False
        )

    @override
    def close(self) -> None:
        if self._owns_session:
            self._session.close()
