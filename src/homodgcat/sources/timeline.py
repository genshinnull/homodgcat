from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

from homodgcat.config import loader as config_loader
from homodgcat.config import models as cm
from homodgcat.core.types import LOCALES, CloseableMixin
from homodgcat.core.version import Version
from homodgcat.sources import base
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader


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
        for session in sessions.values():
            session.close()
        sessions.clear()


def narrow_reader(reader: base.SnapshotReader, tree_paths: tuple[str, ...]) -> base.SnapshotReader:
    return (
        reader.with_tree_paths(tree_paths)
        if isinstance(reader, (GitSnapshotReader, DirectorySnapshotReader))
        else reader
    )


def reader_to_spec(
    reader: base.SnapshotReader, tree_paths: tuple[str, ...] = ()
) -> SnapshotReaderSpec | None:
    if isinstance(reader, GitSnapshotReader):
        return SnapshotReaderSpec("git", str(reader.repo_path), reader.commit_sha, tree_paths)
    if isinstance(reader, DirectorySnapshotReader):
        return SnapshotReaderSpec("directory", str(reader.root_path), "", tree_paths)
    return None


def open_reader_from_spec(
    spec: SnapshotReaderSpec,
    sessions: dict[str, GitRepoSession] | None = None,
    *,
    tree_paths: tuple[str, ...] | None = None,
) -> base.SnapshotReader:
    paths = spec.tree_paths if tree_paths is None else tree_paths
    if spec.kind == "git":
        session = None
        if sessions is not None and (session := sessions.get(spec.path)) is None:
            session = sessions[spec.path] = GitRepoSession(spec.path)
        return GitSnapshotReader(
            spec.path, spec.commit_sha, tree_paths=paths, session=session, verify=False
        )
    return DirectorySnapshotReader(spec.path, tree_paths=paths)


def _has_readable(reader: base.SnapshotReader, *, supplementary: bool = False) -> bool:
    prefixes = (
        tuple(p for loc in LOCALES for p in (loc, f"Readable/{loc}"))
        if supplementary
        else tuple(f"Readable/{loc}" for loc in LOCALES)
    )
    return any(fp.lower().endswith(".txt") for p in prefixes for fp in reader.list_files(p))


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
        if not self._dialogue_cache:
            self._dialogue_cache.append(
                narrow_reader(self.primary_reader, base.DIALOGUE_TREE_PATHS)
            )
        return self._dialogue_cache[0]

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
        return _has_readable(self.readable_reader, supplementary=self.readable_is_supplementary)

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
        self.snapshots: tuple[Snapshot, ...] = rel_snapshots + beta_snapshots
        self._sessions = sessions
        self.latest_rel = rel_snapshots[-1]
        self.previous_rel = rel_snapshots[-2] if len(rel_snapshots) >= 2 else None
        self.latest_beta = beta_snapshots[-1] if beta_snapshots else None
        self.previous_beta_base: Snapshot | None = (
            beta_snapshots[-2]
            if len(beta_snapshots) >= 2
            else self.latest_rel
            if beta_snapshots
            else None
        )

    def active_schema_snapshots(self) -> tuple[Snapshot, ...]:
        return tuple(s for s in (self.previous_rel, self.latest_rel, self.latest_beta) if s)

    @override
    def close(self) -> None:
        for session in self._sessions:
            session.close()


def _subtitle_tree_signature(reader: base.SnapshotReader) -> tuple[tuple[str, str | bytes], ...]:
    paths = [p for loc in LOCALES for p in reader.list_files(f"Subtitle/{loc}")]
    if not paths:
        return ()
    if isinstance(reader, GitSnapshotReader):
        return tuple((p, reader.blob_oid(p) or "") for p in paths)
    return tuple(
        (p, hashlib.sha256(raw).digest())
        for p, raw in zip(paths, base.read_bytes_batch(reader, paths), strict=True)
    )


def _trailing_carried_over_subtitle_indices(
    rel_readers: Sequence[base.SnapshotReader],
) -> set[int]:
    if len(rel_readers) < 2:
        return set()
    carried_over: set[int] = set()
    curr_sig = _subtitle_tree_signature(rel_readers[-1])
    for idx in range(len(rel_readers) - 1, 0, -1):
        prev_sig = _subtitle_tree_signature(rel_readers[idx - 1])
        if not curr_sig:
            curr_sig = prev_sig
            continue
        if prev_sig and curr_sig == prev_sig:
            carried_over.add(idx)
            curr_sig = prev_sig
        else:
            break
    return carried_over


def build_timeline(configs: Sequence[cm.ResolvedSourceConfig]) -> SnapshotTimeline:
    sessions: list[GitRepoSession] = []
    buckets: dict[str, dict[Version, tuple[str, base.SnapshotReader]]] = {
        key: {} for key in ("REL", "BETA", cm.BETA_READABLE_SOURCE_ID)
    }
    try:
        for cfg in configs:
            is_supp = cfg.id == cm.BETA_READABLE_SOURCE_ID
            if is_supp and cfg.channel != "BETA":
                raise base.SourceError(f"Source {cfg.id!r} must use channel='BETA'")
            bname = (
                "REL"
                if cfg.channel == "REL"
                else (cm.BETA_READABLE_SOURCE_ID if is_supp else "BETA")
            )
            bucket = buckets[bname]
            tpaths = base.SUPPLEMENTARY_READABLE_TREE_PATHS if is_supp else base.PRIMARY_TREE_PATHS
            pairs: list[tuple[Version, base.SnapshotReader]] = []
            if cfg.kind == "directory":
                assert cfg.version is not None
                pairs.append((cfg.version, DirectorySnapshotReader(cfg.path, tree_paths=tpaths)))
            elif cfg.commits:
                session = GitRepoSession(cfg.path)
                sessions.append(session)
                verified = session.verify_commits(list(cfg.commits.values()))
                pairs.extend(
                    (
                        ver,
                        GitSnapshotReader(
                            cfg.path,
                            verified[sha],
                            tree_paths=tpaths,
                            session=session,
                            verify=False,
                        ),
                    )
                    for ver, sha in cfg.commits.items()
                )
            for ver, reader in pairs:
                if ver in bucket:
                    raise base.SourceError(
                        f"Duplicate canonical version {ver.label!r} for {bname}: "
                        f"in {bucket[ver][0]!r} and {cfg.id!r}"
                    )
                bucket[ver] = (cfg.id, reader)
        rel_primary, beta_primary, beta_readable = (
            buckets["REL"],
            buckets["BETA"],
            buckets[cm.BETA_READABLE_SOURCE_ID],
        )
        if not rel_primary:
            raise base.SourceError("No REL Data Sources configured")
        rel_versions = sorted(rel_primary)
        latest_rel_ver, latest_rel_rdr = rel_versions[-1], rel_primary[rel_versions[-1]][1]
        carried = _trailing_carried_over_subtitle_indices([rel_primary[v][1] for v in rel_versions])
        rel_snapshots = tuple(
            Snapshot(
                v,
                i,
                rel_primary[v][1],
                rel_primary[v][1],
                False,
                v,
                subtitle_carried_over=(i in carried),
            )
            for i, v in enumerate(rel_versions)
        )
        config_loader.validate_beta_versions(
            latest_rel_ver,
            {v: sid for v, (sid, _) in beta_primary.items()},
            {v: sid for v, (sid, _) in beta_readable.items()},
            error_cls=base.SourceError,
        )
        latest_beta_rd: tuple[base.SnapshotReader, bool, Version] | None = None
        beta_snapshots: list[Snapshot] = []
        for offset, ver in enumerate(sorted(beta_primary)):
            _, reader = beta_primary[ver]
            supp = beta_readable.get(ver)
            if supp is not None and _has_readable(supp[1], supplementary=True):
                latest_beta_rd = (supp[1], True, ver)
            elif _has_readable(reader):
                latest_beta_rd = (reader, False, ver)
            rd_rdr, rd_supp, rd_ver = latest_beta_rd or (latest_rel_rdr, False, latest_rel_ver)
            beta_snapshots.append(
                Snapshot(ver, len(rel_snapshots) + offset, reader, rd_rdr, rd_supp, rd_ver)
            )
        return SnapshotTimeline(
            rel_snapshots=rel_snapshots,
            beta_snapshots=tuple(beta_snapshots),
            sessions=tuple(sessions),
        )
    except Exception:
        for session in sessions:
            session.close()
        raise


def load_timeline(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> SnapshotTimeline:
    return build_timeline(
        config_loader.load_sources_config(sources_path, registry_path=registry_path)
    )
