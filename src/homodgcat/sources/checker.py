from pathlib import Path

import msgspec

from homodgcat.config import models as config_models
from homodgcat.config.loader import load_registry, load_sources_config
from homodgcat.core.types import Channel
from homodgcat.sources.base import SourceError
from homodgcat.sources.git_reader import GitRepoSession, run_git_text


class UnmappedCommit(msgspec.Struct, kw_only=True, frozen=True):
    sha: str
    date: str
    subject: str


class SourceCheckItem(msgspec.Struct, kw_only=True, frozen=True):
    id: str
    path: str
    kind: config_models.SourceKind
    channel: Channel
    ok: bool
    mapped_count: int
    latest_mapped_version: str | None = None
    unmapped_commits: tuple[UnmappedCommit, ...] = ()
    errors: tuple[str, ...] = ()


class SourceCheckReport(msgspec.Struct, kw_only=True, frozen=True):
    ok: bool
    sources: tuple[SourceCheckItem, ...]
    unconfigured: tuple[str, ...] = ()


def _find_unmapped(
    repo: Path, latest_sha: str | None, mapped: set[str]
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
    unmapped = tuple(
        UnmappedCommit(sha=parts[0], date=parts[1], subject=parts[2])
        for line in log.stdout.splitlines()
        if line.strip() and len(parts := line.split("\t", 2)) == 3 and parts[0] not in mapped
    )
    return unmapped, None


def _check_one(source_config: config_models.ResolvedSourceConfig) -> SourceCheckItem:
    errors: list[str] = []
    unmapped: tuple[UnmappedCommit, ...] = ()
    latest_version = (
        source_config.version.label
        if source_config.kind == "directory" and source_config.version
        else None
    )
    if not source_config.path.is_dir():
        label = "Directory" if source_config.kind == "directory" else "Git repository path"
        errors.append(f"{label} does not exist: {source_config.path}")
    elif source_config.kind == "git":
        mapped, latest_sha = set[str](), None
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
                        latest_sha, latest_version = verified_commits[sha], version.label
                        mapped.add(latest_sha)
        if (
            not errors
            and (
                source_config.channel == "BETA"
                or source_config.id == config_models.REL_CURRENT_SOURCE_ID
            )
            and (latest_sha is not None or not source_config.commits)
        ):
            unmapped, log_err = _find_unmapped(source_config.path, latest_sha, mapped)
            if log_err:
                errors.append(log_err)
    return SourceCheckItem(
        id=source_config.id,
        path=str(source_config.path),
        kind=source_config.kind,
        channel=source_config.channel,
        ok=not errors,
        mapped_count=1 if source_config.kind == "directory" else len(source_config.commits),
        latest_mapped_version=latest_version,
        unmapped_commits=unmapped,
        errors=tuple(errors),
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
    return SourceCheckReport(
        ok=all(item.ok for item in items), sources=items, unconfigured=unconfigured
    )
