from collections.abc import Sequence
from pathlib import Path

import msgspec

from homodgcat.config import models as cm
from homodgcat.config.loader import load_registry, load_sources_config
from homodgcat.core.types import Channel
from homodgcat.core.version import Version
from homodgcat.sources.base import SourceError
from homodgcat.sources.git_reader import GitRepoSession, run_git_text

_PRIMARY_COVERAGE_DIRS: tuple[str, ...] = (
    "BinOutput",
    "ExcelBinOutput",
    "Readable",
    "Subtitle",
    "TextMap",
)
_SUPPLEMENTARY_COVERAGE_DIRS: tuple[str, ...] = ("CHS", "EN", "Readable")


class UnmappedCommit(msgspec.Struct, kw_only=True, frozen=True):
    sha: str
    date: str
    subject: str
    dirs_present: tuple[str, ...] = ()
    dirs_changed: tuple[str, ...] = ()


class SourceCheckItem(msgspec.Struct, kw_only=True, frozen=True):
    id: str
    path: str
    kind: cm.SourceKind
    channel: Channel
    ok: bool
    mapped_count: int
    supplementary: bool = False
    latest_mapped_version: str | None = None
    latest_dirs_present: tuple[str, ...] = ()
    latest_dirs_changed: tuple[str, ...] = ()
    unmapped_commits: tuple[UnmappedCommit, ...] = ()
    errors: tuple[str, ...] = ()


class SourceCheckReport(msgspec.Struct, kw_only=True, frozen=True):
    ok: bool
    sources: tuple[SourceCheckItem, ...]
    unconfigured: tuple[str, ...] = ()
    distinct_versions: int = 0
    rel_versions: int = 0
    beta_versions: int = 0
    latest_rel: str | None = None
    previous_rel: str | None = None
    latest_beta: str | None = None
    previous_beta_base: str | None = None


def _git_watched_dirs(repo: Path, args: Sequence[str], watched: tuple[str, ...]) -> tuple[str, ...]:
    proc = run_git_text(repo, (*args, "--", *watched))
    if proc.returncode != 0:
        return ()
    found = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return tuple(name for name in watched if name in found)


def _git_dirs_changed(
    repo: Path, sha: str, base_sha: str | None, watched: tuple[str, ...]
) -> tuple[str, ...]:
    if base_sha is None:
        parent = run_git_text(repo, ("rev-parse", "--verify", f"{sha}^"))
        if parent.returncode != 0:
            return _git_watched_dirs(repo, ("ls-tree", "--name-only", sha), watched)
        base_sha = parent.stdout.strip()
    return _git_watched_dirs(
        repo, ("diff-tree", "--no-commit-id", "--name-only", base_sha, sha), watched
    )


def _find_unmapped(
    repo: Path, latest_sha: str | None, mapped: set[str], watched: tuple[str, ...]
) -> tuple[tuple[UnmappedCommit, ...], str | None]:
    head = run_git_text(repo, ("rev-parse", "--verify", "HEAD^{commit}"))
    if head.returncode != 0:
        return (), f"Cannot resolve HEAD in {repo}: {head.stderr.strip()}"
    if head.stdout.strip() in mapped:
        return (), None
    is_anc = (
        latest_sha is not None
        and run_git_text(repo, ("merge-base", "--is-ancestor", latest_sha, "HEAD")).returncode == 0
    )
    base_log = ("log", "--first-parent", "--format=%H%x09%cs%x09%s")
    log = run_git_text(
        repo, (*base_log, f"{latest_sha}..HEAD") if is_anc else (*base_log, "-n", "20", "HEAD")
    )
    if log.returncode != 0:
        return (), f"git log failed in {repo}: {log.stderr.strip()}"
    diff_base = latest_sha if is_anc else None
    unmapped = tuple(
        UnmappedCommit(
            sha=p[0],
            date=p[1],
            subject=p[2],
            dirs_present=_git_watched_dirs(repo, ("ls-tree", "--name-only", p[0]), watched),
            dirs_changed=_git_dirs_changed(repo, p[0], diff_base, watched),
        )
        for line in log.stdout.splitlines()
        if line.strip() and len(p := line.split("\t", 2)) == 3 and p[0] not in mapped
    )
    return unmapped, None


def _check_one(cfg: cm.ResolvedSourceConfig) -> SourceCheckItem:
    errors: list[str] = []
    unmapped: tuple[UnmappedCommit, ...] = ()
    watched = (
        _SUPPLEMENTARY_COVERAGE_DIRS
        if cfg.id == cm.BETA_READABLE_SOURCE_ID
        else _PRIMARY_COVERAGE_DIRS
    )
    latest_dirs_present = latest_dirs_changed = ()
    latest_version = cfg.version.label if cfg.kind == "directory" and cfg.version else None
    if not cfg.path.is_dir():
        label = "Directory" if cfg.kind == "directory" else "Git repository path"
        errors.append(f"{label} does not exist: {cfg.path}")
    elif cfg.kind == "directory":
        latest_dirs_present = tuple(name for name in watched if (cfg.path / name).is_dir())
    else:
        mapped, latest_sha, prev_sha = set[str](), None, None
        with GitRepoSession(cfg.path) as session:
            if not cfg.commits:
                try:
                    session.verify_commit("HEAD")
                except SourceError as exc:
                    errors.append(f"Invalid Git repository {cfg.path}: {exc}")
            else:
                try:
                    verified = session.verify_commits(list(cfg.commits.values()))
                except SourceError:
                    verified = {}
                    for ver, sha in cfg.commits.items():
                        try:
                            verified[sha] = session.verify_commit(sha)
                        except SourceError as exc:
                            errors.append(f"Version {ver.label} ({sha}): {exc}")
                for ver, sha in cfg.commits.items():
                    if sha in verified:
                        prev_sha, latest_sha, latest_version = latest_sha, verified[sha], ver.label
                        mapped.add(latest_sha)
        if not errors and latest_sha is not None:
            latest_dirs_present = _git_watched_dirs(
                cfg.path, ("ls-tree", "--name-only", latest_sha), watched
            )
            latest_dirs_changed = _git_dirs_changed(cfg.path, latest_sha, prev_sha, watched)
        if (
            not errors
            and (cfg.channel == "BETA" or cfg.id == cm.REL_CURRENT_SOURCE_ID)
            and (latest_sha is not None or not cfg.commits)
        ):
            unmapped, log_err = _find_unmapped(cfg.path, latest_sha, mapped, watched)
            if log_err:
                errors.append(log_err)
    return SourceCheckItem(
        id=cfg.id,
        path=str(cfg.path),
        kind=cfg.kind,
        channel=cfg.channel,
        ok=not errors,
        mapped_count=1 if cfg.kind == "directory" else len(cfg.commits),
        supplementary=cfg.id == cm.BETA_READABLE_SOURCE_ID,
        latest_mapped_version=latest_version,
        latest_dirs_present=latest_dirs_present,
        latest_dirs_changed=latest_dirs_changed,
        unmapped_commits=unmapped,
        errors=tuple(errors),
    )


def check_sources(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> SourceCheckReport:
    registry = load_registry(registry_path)
    configs = load_sources_config(sources_path, registry_path=registry_path)
    configured = {cfg.id for cfg in configs}
    items = tuple(_check_one(cfg) for cfg in configs)
    by_ch: dict[Channel, set[Version]] = {"REL": set(), "BETA": set()}
    for cfg in configs:
        if cfg.id != cm.BETA_READABLE_SOURCE_ID:
            by_ch[cfg.channel].update((cfg.version,) if cfg.version is not None else cfg.commits)
    rel_sorted, beta_sorted = sorted(by_ch["REL"]), sorted(by_ch["BETA"])
    latest_rel = rel_sorted[-1].label if rel_sorted else None
    return SourceCheckReport(
        ok=all(item.ok for item in items),
        sources=items,
        unconfigured=tuple(sid for sid in registry.entries if sid not in configured),
        distinct_versions=len(rel_sorted) + len(beta_sorted),
        rel_versions=len(rel_sorted),
        beta_versions=len(beta_sorted),
        latest_rel=latest_rel,
        previous_rel=rel_sorted[-2].label if len(rel_sorted) >= 2 else None,
        latest_beta=beta_sorted[-1].label if beta_sorted else None,
        previous_beta_base=(
            beta_sorted[-2].label
            if len(beta_sorted) >= 2
            else (latest_rel if beta_sorted else None)
        ),
    )
