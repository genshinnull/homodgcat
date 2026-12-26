from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

from homodgcat.config import loader as cl
from homodgcat.config import models as cm
from homodgcat.core.types import LOCALES, CloseableMixin
from homodgcat.core.version import Version
from homodgcat.sources import base
from homodgcat.sources.dir_reader import DirectorySnapshotReader as _DirRdr
from homodgcat.sources.git_reader import GitRepoSession
from homodgcat.sources.git_reader import GitSnapshotReader as _GitRdr


@dataclass(frozen=True, slots=True)
class SnapshotReaderSpec:
    kind: cm.SourceKind
    path: str
    commit_sha: str = ""
    tree_paths: tuple[str, ...] = ()


@contextlib.contextmanager
def git_sessions() -> Generator[dict[str, GitRepoSession]]:
    sessions: dict[str, GitRepoSession] = {}
    try:
        yield sessions
    finally:
        for s in sessions.values():
            s.close()
        sessions.clear()


def narrow_reader(reader: base.SnapshotReader, tree_paths: tuple[str, ...]) -> base.SnapshotReader:
    return reader.with_tree_paths(tree_paths) if isinstance(reader, (_GitRdr, _DirRdr)) else reader


def reader_to_spec(
    reader: base.SnapshotReader, tree_paths: tuple[str, ...] = ()
) -> SnapshotReaderSpec | None:
    if isinstance(reader, _GitRdr):
        return SnapshotReaderSpec("git", str(reader.repo_path), reader.commit_sha, tree_paths)
    if isinstance(reader, _DirRdr):
        return SnapshotReaderSpec("directory", str(reader.root_path), "", tree_paths)
    return None


def open_reader_from_spec(
    spec: SnapshotReaderSpec,
    sessions: dict[str, GitRepoSession] | None = None,
    *,
    tree_paths: tuple[str, ...] | None = None,
) -> base.SnapshotReader:
    paths = spec.tree_paths if tree_paths is None else tree_paths
    if spec.kind != "git":
        return _DirRdr(spec.path, tree_paths=paths)
    if sessions is not None and spec.path not in sessions:
        sessions[spec.path] = GitRepoSession(spec.path)
    ses = None if sessions is None else sessions[spec.path]
    return _GitRdr(spec.path, spec.commit_sha, tree_paths=paths, session=ses, verify=False)


def _has_readable(r: base.SnapshotReader, *, supp: bool = False) -> bool:
    pfxs = (*(f"Readable/{loc}" for loc in LOCALES), *(LOCALES if supp else ()))
    return any(fp.lower().endswith(".txt") for p in pfxs for fp in r.list_files(p))


@dataclass(frozen=True, slots=True)
class Snapshot:
    version: Version
    seq_idx: int
    primary_reader: base.SnapshotReader
    readable_reader: base.SnapshotReader
    readable_is_supplementary: bool
    readable_version: Version
    subtitle_carried_over: bool = False
    _dialogue_cache: list[base.SnapshotReader] = field(
        default_factory=list, init=False, repr=False, compare=False
    )

    def open_dialogue_reader(self) -> base.SnapshotReader:
        if not (c := self._dialogue_cache):
            c.append(narrow_reader(self.primary_reader, base.DIALOGUE_TREE_PATHS))
        return c[0]

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        return self.primary_reader.list_files(prefix)

    def has_file(self, path: str) -> bool:
        return self.primary_reader.has_file(path)

    def read_bytes(self, path: str) -> bytes:
        return self.primary_reader.read_bytes(path)

    @property
    def has_textmap(self) -> bool:
        return bool(self.primary_reader.list_files("TextMap"))

    @property
    def has_readable(self) -> bool:
        return _has_readable(self.readable_reader, supp=self.readable_is_supplementary)

    @property
    def has_subtitle(self) -> bool:
        return not self.subtitle_carried_over and any(
            self.primary_reader.list_files(f"Subtitle/{loc}") for loc in LOCALES
        )


class SnapshotTimeline(CloseableMixin):
    def __init__(
        self,
        *,
        rel_snapshots: tuple[Snapshot, ...],
        beta_snapshots: tuple[Snapshot, ...],
        sessions: tuple[GitRepoSession, ...],
    ) -> None:
        if not rel_snapshots:
            raise base.SourceError("SnapshotTimeline requires at least one REL snapshot")
        self.rel_snapshots, self.beta_snapshots = rel_snapshots, beta_snapshots
        self.snapshots, self._sessions = rel_snapshots + beta_snapshots, sessions
        r, b = rel_snapshots, beta_snapshots
        self.latest_rel, self.previous_rel = r[-1], r[-2] if len(r) >= 2 else None
        self.latest_beta = b[-1] if b else None
        self.previous_beta_base = b[-2] if len(b) >= 2 else (r[-1] if b else None)

    def active_schema_snapshots(self) -> tuple[Snapshot, ...]:
        return tuple(s for s in (self.previous_rel, self.latest_rel, self.latest_beta) if s)

    @override
    def close(self) -> None:
        for s in self._sessions:
            s.close()


def _sub_sig(r: base.SnapshotReader) -> tuple[tuple[str, str | bytes], ...]:
    paths = [p for loc in LOCALES for p in r.list_files(f"Subtitle/{loc}")]
    if not paths:
        return ()
    if isinstance(r, _GitRdr):
        return tuple((p, r.blob_oid(p) or "") for p in paths)
    raws = base.read_bytes_batch(r, paths)
    return tuple((p, hashlib.sha256(b).digest()) for p, b in zip(paths, raws, strict=True))


type _Bucket = dict[Version, tuple[str, base.SnapshotReader]]


def build_timeline(configs: Sequence[cm.ResolvedSourceConfig]) -> SnapshotTimeline:
    sessions, br_id = list[GitRepoSession](), cm.BETA_READABLE_SOURCE_ID
    bkts: dict[str, _Bucket] = {"REL": {}, "BETA": {}, br_id: {}}
    try:
        for cfg in configs:
            is_supp = cfg.id == br_id
            if is_supp and cfg.channel != "BETA":
                raise base.SourceError(f"Source {cfg.id!r} must use channel='BETA'")
            bname = "REL" if cfg.channel == "REL" else (br_id if is_supp else "BETA")
            tp = base.SUPPLEMENTARY_READABLE_TREE_PATHS if is_supp else base.PRIMARY_TREE_PATHS
            if cfg.kind == "directory":
                assert cfg.version is not None
                pairs: Sequence[tuple[Version, base.SnapshotReader]] = (
                    (cfg.version, _DirRdr(cfg.path, tree_paths=tp)),
                )
            elif cfg.commits:
                sessions.append(ses := GitRepoSession(cfg.path))
                vm = ses.verify_commits(list(cfg.commits.values()))
                pairs = [
                    (v, _GitRdr(cfg.path, vm[s], tree_paths=tp, session=ses, verify=False))
                    for v, s in cfg.commits.items()
                ]
            else:
                continue
            bkt = bkts[bname]
            for ver, rdr in pairs:
                if ver in bkt:
                    raise base.SourceError(
                        f"Duplicate canonical version {ver.label!r} for {bname}: "
                        f"in {bkt[ver][0]!r} and {cfg.id!r}"
                    )
                bkt[ver] = (cfg.id, rdr)
        rel_p, beta_p, beta_r = bkts["REL"], bkts["BETA"], bkts[br_id]
        if not rel_p:
            raise base.SourceError("No REL Data Sources configured")
        rel_vs = sorted(rel_p)
        rel_rdrs = [rel_p[v][1] for v in rel_vs]
        carried, curr = set[int](), _sub_sig(rel_rdrs[-1]) if len(rel_rdrs) >= 2 else ()
        for i in range(len(rel_rdrs) - 1, 0, -1):
            if not curr:
                curr = _sub_sig(rel_rdrs[i - 1])
            elif curr == _sub_sig(rel_rdrs[i - 1]):
                carried.add(i)
            else:
                break
        rel_snaps = tuple(
            Snapshot(v, i, rel_rdrs[i], rel_rdrs[i], False, v, subtitle_carried_over=i in carried)
            for i, v in enumerate(rel_vs)
        )
        bp_s, br_s = {v: s for v, (s, _) in beta_p.items()}, {v: s for v, (s, _) in beta_r.items()}
        cl.validate_beta_versions(rel_vs[-1], bp_s, br_s, error_cls=base.SourceError)
        last_rd: tuple[base.SnapshotReader, bool, Version] = (rel_rdrs[-1], False, rel_vs[-1])
        beta_snaps: list[Snapshot] = []
        for idx, v in enumerate(sorted(beta_p), len(rel_snaps)):
            rdr = beta_p[v][1]
            if (supp := beta_r.get(v)) and _has_readable(supp[1], supp=True):
                last_rd = (supp[1], True, v)
            elif _has_readable(rdr):
                last_rd = (rdr, False, v)
            beta_snaps.append(Snapshot(v, idx, rdr, *last_rd))
        return SnapshotTimeline(
            rel_snapshots=rel_snaps, beta_snapshots=tuple(beta_snaps), sessions=tuple(sessions)
        )
    except Exception:
        for s in sessions:
            s.close()
        raise


def load_timeline(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> SnapshotTimeline:
    return build_timeline(cl.load_sources_config(sources_path, registry_path=registry_path))
