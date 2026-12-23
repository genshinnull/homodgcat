from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

from homodgcat.config import loader as config_loader
from homodgcat.config import models as config_models
from homodgcat.core.types import LOCALES, CloseableMixin
from homodgcat.core.version import Version
from homodgcat.sources import base
from homodgcat.sources.dir_reader import DirectorySnapshotReader
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader


@dataclass(frozen=True, slots=True)
class SnapshotReaderSpec:
    kind: config_models.SourceKind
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


def _has_official_readable(reader: base.SnapshotReader) -> bool:
    return any(
        file_path.lower().endswith(".txt")
        for locale in LOCALES
        for file_path in reader.list_files(f"Readable/{locale}")
    )


def _has_supplementary_readable(reader: base.SnapshotReader) -> bool:
    return any(
        file_path.lower().endswith(".txt")
        for locale in LOCALES
        for prefix in (locale, f"Readable/{locale}")
        for file_path in reader.list_files(prefix)
    )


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
        return (
            _has_supplementary_readable(self.readable_reader)
            if self.readable_is_supplementary
            else _has_official_readable(self.readable_reader)
        )

    @property
    def has_subtitle(self) -> bool:
        return not self.subtitle_carried_over and any(
            self.primary_reader.list_files(f"Subtitle/{locale}") for locale in LOCALES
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
        return tuple(
            snapshot
            for snapshot in (self.previous_rel, self.latest_rel, self.latest_beta)
            if snapshot
        )

    @override
    def close(self) -> None:
        for session in self._sessions:
            session.close()


def _subtitle_tree_signature(
    reader: base.SnapshotReader,
) -> tuple[tuple[str, str | bytes], ...]:
    paths = [path for locale in LOCALES for path in reader.list_files(f"Subtitle/{locale}")]
    if not paths:
        return ()
    if isinstance(reader, GitSnapshotReader):
        return tuple((path, reader.blob_oid(path) or "") for path in paths)
    blobs = base.read_bytes_batch(reader, paths)
    return tuple(
        (path, hashlib.sha256(raw).digest()) for path, raw in zip(paths, blobs, strict=True)
    )


def _trailing_carried_over_subtitle_indices(
    rel_readers: Sequence[base.SnapshotReader],
) -> set[int]:
    if len(rel_readers) < 2:
        return set()
    signatures: dict[int, tuple[tuple[str, str | bytes], ...]] = {}

    def get_sig(idx: int) -> tuple[tuple[str, str | bytes], ...]:
        if idx not in signatures:
            signatures[idx] = _subtitle_tree_signature(rel_readers[idx])
        return signatures[idx]

    carried_over: set[int] = set()
    for idx in range(len(rel_readers) - 1, 0, -1):
        curr_sig = get_sig(idx)
        if not curr_sig:
            continue
        prev_sig = get_sig(idx - 1)
        if prev_sig and curr_sig == prev_sig:
            carried_over.add(idx)
        else:
            break
    return carried_over


def build_timeline(configs: Sequence[config_models.ResolvedSourceConfig]) -> SnapshotTimeline:
    sessions: list[GitRepoSession] = []
    buckets: dict[str, dict[Version, tuple[str, base.SnapshotReader]]] = {
        key: {} for key in ("REL", "BETA", config_models.BETA_READABLE_SOURCE_ID)
    }
    try:
        for source_config in configs:
            is_supplementary = source_config.id == config_models.BETA_READABLE_SOURCE_ID
            if is_supplementary and source_config.channel != "BETA":
                raise base.SourceError(f"Source {source_config.id!r} must use channel='BETA'")
            bucket_name = (
                "REL"
                if source_config.channel == "REL"
                else (config_models.BETA_READABLE_SOURCE_ID if is_supplementary else "BETA")
            )
            bucket = buckets[bucket_name]
            tree_paths = (
                base.SUPPLEMENTARY_READABLE_TREE_PATHS
                if is_supplementary
                else base.PRIMARY_TREE_PATHS
            )
            pairs: list[tuple[Version, base.SnapshotReader]] = []
            if source_config.kind == "directory":
                assert source_config.version is not None
                pairs.append(
                    (
                        source_config.version,
                        DirectorySnapshotReader(source_config.path, tree_paths=tree_paths),
                    )
                )
            elif source_config.commits:
                session = GitRepoSession(source_config.path)
                sessions.append(session)
                verified_commits = session.verify_commits(list(source_config.commits.values()))
                for version, sha in source_config.commits.items():
                    pairs.append(
                        (
                            version,
                            GitSnapshotReader(
                                source_config.path,
                                verified_commits[sha],
                                tree_paths=tree_paths,
                                session=session,
                                verify=False,
                            ),
                        )
                    )
            for version, reader in pairs:
                if version in bucket:
                    raise base.SourceError(
                        f"Duplicate canonical version {version.label!r} for {bucket_name}: "
                        f"in {bucket[version][0]!r} and {source_config.id!r}"
                    )
                bucket[version] = (source_config.id, reader)

        rel_primary = buckets["REL"]
        beta_primary = buckets["BETA"]
        beta_readable = buckets[config_models.BETA_READABLE_SOURCE_ID]
        if not rel_primary:
            raise base.SourceError("No REL Data Sources configured")
        rel_versions = sorted(rel_primary)
        latest_rel_version, latest_rel_reader = rel_versions[-1], rel_primary[rel_versions[-1]][1]
        carried_over_subtitles = _trailing_carried_over_subtitle_indices(
            [rel_primary[version][1] for version in rel_versions]
        )
        rel_snapshots = tuple(
            Snapshot(
                version,
                idx,
                rel_primary[version][1],
                rel_primary[version][1],
                False,
                version,
                subtitle_carried_over=(idx in carried_over_subtitles),
            )
            for idx, version in enumerate(rel_versions)
        )
        for is_supplementary_beta, bucket in ((False, beta_primary), (True, beta_readable)):
            for version, (source_id, _) in sorted(bucket.items()):
                if version.code <= latest_rel_version.code:
                    raise base.SourceError(
                        f"Retired BETA {version.label!r} in {source_id!r} "
                        f"(latest REL {latest_rel_version.label!r})"
                    )
                if is_supplementary_beta and version not in beta_primary:
                    raise base.SourceError(
                        f"Orphan {config_models.BETA_READABLE_SOURCE_ID!r} {version.label!r}"
                    )
        latest_beta_readable: tuple[base.SnapshotReader, bool, Version] | None = None
        beta_snapshots: list[Snapshot] = []
        for offset, version in enumerate(sorted(beta_primary)):
            _, reader = beta_primary[version]
            supp_entry = beta_readable.get(version)
            if supp_entry is not None and _has_supplementary_readable(supp_entry[1]):
                latest_beta_readable = (supp_entry[1], True, version)
            elif _has_official_readable(reader):
                latest_beta_readable = (reader, False, version)
            readable_reader, readable_is_supplementary, readable_version = (
                latest_beta_readable
                if latest_beta_readable is not None
                else (latest_rel_reader, False, latest_rel_version)
            )
            beta_snapshots.append(
                Snapshot(
                    version,
                    len(rel_snapshots) + offset,
                    reader,
                    readable_reader,
                    readable_is_supplementary,
                    readable_version,
                )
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
    sources_path: str | Path = config_models.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = config_models.DEFAULT_REGISTRY_PATH,
) -> SnapshotTimeline:
    return build_timeline(
        config_loader.load_sources_config(sources_path, registry_path=registry_path)
    )
