from pathlib import Path

import msgspec

from homodgcat.config import models as config_models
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
    kind: config_models.SourceKind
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


def _watched_dirs(source_id: str) -> tuple[str, ...]:
    return (
        _SUPPLEMENTARY_COVERAGE_DIRS
        if source_id == config_models.BETA_READABLE_SOURCE_ID
        else _PRIMARY_COVERAGE_DIRS
    )


def _git_dirs_present(repo: Path, sha: str, watched: tuple[str, ...]) -> tuple[str, ...]:
    proc = run_git_text(repo, ("ls-tree", "--name-only", sha, "--", *watched))
    if proc.returncode != 0:
        return ()
    found = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return tuple(name for name in watched if name in found)


def _git_dirs_changed(
    repo: Path, sha: str, base_sha: str | None, watched: tuple[str, ...]
) -> tuple[str, ...]:
    compare_base = base_sha
    if compare_base is None:
        parent = run_git_text(repo, ("rev-parse", "--verify", f"{sha}^"))
        if parent.returncode != 0:
            return _git_dirs_present(repo, sha, watched)
        compare_base = parent.stdout.strip()
    proc = run_git_text(
        repo, ("diff-tree", "--no-commit-id", "--name-only", compare_base, sha, "--", *watched)
    )
    if proc.returncode != 0:
        return ()
    found = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return tuple(name for name in watched if name in found)


def _find_unmapped(
    repo: Path, latest_sha: str | None, mapped: set[str], watched: tuple[str, ...]
) -> tuple[tuple[UnmappedCommit, ...], str | None]:
    head = run_git_text(repo, ("rev-parse", "--verify", "HEAD^{commit}"))
    if head.returncode != 0:
        return (), f"Cannot resolve HEAD in {repo}: {head.stderr.strip()}"
    if head.stdout.strip() in mapped:
        return (), None
    is_ancestor = (
        latest_sha is not None
        and run_git_text(repo, ("merge-base", "--is-ancestor", latest_sha, "HEAD")).returncode == 0
    )
    base_log = ("log", "--first-parent", "--format=%H%x09%cs%x09%s")
    args = (*base_log, f"{latest_sha}..HEAD") if is_ancestor else (*base_log, "-n", "20", "HEAD")
    log = run_git_text(repo, args)
    if log.returncode != 0:
        return (), f"git log failed in {repo}: {log.stderr.strip()}"
    diff_base = latest_sha if is_ancestor else None
    unmapped = tuple(
        UnmappedCommit(
            sha=parts[0],
            date=parts[1],
            subject=parts[2],
            dirs_present=_git_dirs_present(repo, parts[0], watched),
            dirs_changed=_git_dirs_changed(repo, parts[0], diff_base, watched),
        )
        for line in log.stdout.splitlines()
        if line.strip() and len(parts := line.split("\t", 2)) == 3 and parts[0] not in mapped
    )
    return unmapped, None


def _check_one(source_config: config_models.ResolvedSourceConfig) -> SourceCheckItem:
    errors: list[str] = []
    unmapped: tuple[UnmappedCommit, ...] = ()
    watched = _watched_dirs(source_config.id)
    latest_dirs_present: tuple[str, ...] = ()
    latest_dirs_changed: tuple[str, ...] = ()
    latest_version = (
        source_config.version.label
        if source_config.kind == "directory" and source_config.version
        else None
    )
    if not source_config.path.is_dir():
        label = "Directory" if source_config.kind == "directory" else "Git repository path"
        errors.append(f"{label} does not exist: {source_config.path}")
    elif source_config.kind == "directory":
        latest_dirs_present = tuple(
            name for name in watched if (source_config.path / name).is_dir()
        )
    elif source_config.kind == "git":
        mapped, latest_sha, prev_sha = set[str](), None, None
        with GitRepoSession(source_config.path) as session:
            if not source_config.commits:
                try:
                    session.verify_commit("HEAD")
                except SourceError as exc:
                    errors.append(f"Invalid Git repository {source_config.path}: {exc}")
            else:
                try:
                    verified_commits = session.verify_commits(list(source_config.commits.values()))
                except SourceError:
                    verified_commits = {}
                    for version, sha in source_config.commits.items():
                        try:
                            verified_commits[sha] = session.verify_commit(sha)
                        except SourceError as exc:
                            errors.append(f"Version {version.label} ({sha}): {exc}")
                for version, sha in source_config.commits.items():
                    if sha in verified_commits:
                        prev_sha = latest_sha
                        latest_sha, latest_version = verified_commits[sha], version.label
                        mapped.add(latest_sha)
        if not errors and latest_sha is not None:
            latest_dirs_present = _git_dirs_present(source_config.path, latest_sha, watched)
            latest_dirs_changed = _git_dirs_changed(
                source_config.path, latest_sha, prev_sha, watched
            )
        if (
            not errors
            and (
                source_config.channel == "BETA"
                or source_config.id == config_models.REL_CURRENT_SOURCE_ID
            )
            and (latest_sha is not None or not source_config.commits)
        ):
            unmapped, log_err = _find_unmapped(source_config.path, latest_sha, mapped, watched)
            if log_err:
                errors.append(log_err)
    return SourceCheckItem(
        id=source_config.id,
        path=str(source_config.path),
        kind=source_config.kind,
        channel=source_config.channel,
        ok=not errors,
        mapped_count=1 if source_config.kind == "directory" else len(source_config.commits),
        supplementary=source_config.id == config_models.BETA_READABLE_SOURCE_ID,
        latest_mapped_version=latest_version,
        latest_dirs_present=latest_dirs_present,
        latest_dirs_changed=latest_dirs_changed,
        unmapped_commits=unmapped,
        errors=tuple(errors),
    )


def _summarize_configured_versions(
    configs: tuple[config_models.ResolvedSourceConfig, ...],
) -> tuple[int, int, str | None, str | None, str | None, str | None]:
    rel_versions: list[Version] = []
    beta_versions: list[Version] = []
    for cfg in configs:
        if cfg.id == config_models.BETA_READABLE_SOURCE_ID:
            continue
        versions = (cfg.version,) if cfg.version is not None else tuple(cfg.commits)
        if cfg.channel == "REL":
            rel_versions.extend(versions)
        else:
            beta_versions.extend(versions)
    rel_sorted = sorted(set(rel_versions))
    beta_sorted = sorted(set(beta_versions))
    latest_rel = rel_sorted[-1].label if rel_sorted else None
    previous_rel = rel_sorted[-2].label if len(rel_sorted) >= 2 else None
    latest_beta = beta_sorted[-1].label if beta_sorted else None
    previous_beta_base = (
        beta_sorted[-2].label if len(beta_sorted) >= 2 else (latest_rel if beta_sorted else None)
    )
    return (
        len(rel_sorted),
        len(beta_sorted),
        latest_rel,
        previous_rel,
        latest_beta,
        previous_beta_base,
    )


def check_sources(
    sources_path: str | Path = config_models.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = config_models.DEFAULT_REGISTRY_PATH,
) -> SourceCheckReport:
    registry = load_registry(registry_path)
    configs = load_sources_config(sources_path, registry_path=registry_path)
    configured = {config.id for config in configs}
    items = tuple(_check_one(config) for config in configs)
    unconfigured = tuple(source_id for source_id in registry.entries if source_id not in configured)
    (
        rel_count,
        beta_count,
        latest_rel,
        previous_rel,
        latest_beta,
        previous_beta_base,
    ) = _summarize_configured_versions(configs)
    return SourceCheckReport(
        ok=all(item.ok for item in items),
        sources=items,
        unconfigured=unconfigured,
        distinct_versions=rel_count + beta_count,
        rel_versions=rel_count,
        beta_versions=beta_count,
        latest_rel=latest_rel,
        previous_rel=previous_rel,
        latest_beta=latest_beta,
        previous_beta_base=previous_beta_base,
    )
