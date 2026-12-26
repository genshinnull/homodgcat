from pathlib import Path

import msgspec

from homodgcat.config import models as cm
from homodgcat.config.loader import load_registry, load_sources_config
from homodgcat.core.types import Channel
from homodgcat.core.version import Version
from homodgcat.sources.base import SourceError
from homodgcat.sources.git_reader import GitRepoSession, run_git_text

_PRIMARY_DIRS = ("BinOutput", "ExcelBinOutput", "Readable", "Subtitle", "TextMap")
_SUPP_DIRS = ("CHS", "EN", "Readable")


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


def _git_dirs(repo: Path, watched: tuple[str, ...], *args: str) -> tuple[str, ...]:
    if (proc := run_git_text(repo, (*args, "--", *watched))).returncode != 0:
        return ()
    found = {ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}
    return tuple(n for n in watched if n in found)


def _git_changed(
    repo: Path, sha: str, base_sha: str | None, watched: tuple[str, ...]
) -> tuple[str, ...]:
    if base_sha is None:
        if (parent := run_git_text(repo, ("rev-parse", "--verify", f"{sha}^"))).returncode != 0:
            return _git_dirs(repo, watched, "ls-tree", "--name-only", sha)
        base_sha = parent.stdout.strip()
    return _git_dirs(repo, watched, "diff-tree", "--no-commit-id", "--name-only", base_sha, sha)


def _find_unmapped(
    repo: Path, latest_sha: str | None, mapped: set[str], watched: tuple[str, ...]
) -> tuple[tuple[UnmappedCommit, ...], str | None]:
    if (head := run_git_text(repo, ("rev-parse", "--verify", "HEAD^{commit}"))).returncode != 0:
        return (), f"Cannot resolve HEAD in {repo}: {head.stderr.strip()}"
    if head.stdout.strip() in mapped:
        return (), None
    anc = (
        latest_sha is not None
        and run_git_text(repo, ("merge-base", "--is-ancestor", latest_sha, "HEAD")).returncode == 0
    )
    rev = (f"{latest_sha}..HEAD",) if anc else ("-n", "20", "HEAD")
    log = run_git_text(repo, ("log", "--first-parent", "--format=%H%x09%cs%x09%s", *rev))
    if log.returncode != 0:
        return (), f"git log failed in {repo}: {log.stderr.strip()}"
    base_sha = latest_sha if anc else None
    return tuple(
        UnmappedCommit(
            sha=p[0],
            date=p[1],
            subject=p[2],
            dirs_present=_git_dirs(repo, watched, "ls-tree", "--name-only", p[0]),
            dirs_changed=_git_changed(repo, p[0], base_sha, watched),
        )
        for ln in log.stdout.splitlines()
        if len(p := ln.split("\t", 2)) == 3 and p[0] not in mapped
    ), None


def _check_one(cfg: cm.ResolvedSourceConfig) -> SourceCheckItem:
    errors, unmapped = list[str](), tuple[UnmappedCommit, ...]()
    is_supp = cfg.id == cm.BETA_READABLE_SOURCE_ID
    watched, present, changed = _SUPP_DIRS if is_supp else _PRIMARY_DIRS, (), ()
    latest_ver = cfg.version.label if cfg.kind == "directory" and cfg.version else None
    if not cfg.path.is_dir():
        lbl = "Directory" if cfg.kind == "directory" else "Git repository path"
        errors.append(f"{lbl} does not exist: {cfg.path}")
    elif cfg.kind == "directory":
        present = tuple(n for n in watched if (cfg.path / n).is_dir())
    else:
        mapped, latest_sha, prev_sha = set[str](), None, None
        with GitRepoSession(cfg.path) as ses:
            if not cfg.commits:
                try:
                    ses.verify_commit("HEAD")
                except SourceError as exc:
                    errors.append(f"Invalid Git repository {cfg.path}: {exc}")
            else:
                try:
                    vm = ses.verify_commits(list(cfg.commits.values()))
                except SourceError:
                    vm = {}
                    for ver, sha in cfg.commits.items():
                        try:
                            vm[sha] = ses.verify_commit(sha)
                        except SourceError as exc:
                            errors.append(f"Version {ver.label} ({sha}): {exc}")
                for ver, sha in cfg.commits.items():
                    if sha in vm:
                        prev_sha, latest_sha, latest_ver = latest_sha, vm[sha], ver.label
                        mapped.add(latest_sha)
        if not errors:
            if latest_sha is not None:
                present = _git_dirs(cfg.path, watched, "ls-tree", "--name-only", latest_sha)
                changed = _git_changed(cfg.path, latest_sha, prev_sha, watched)
            if cfg.channel == "BETA" or cfg.id == cm.REL_CURRENT_SOURCE_ID:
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
        supplementary=is_supp,
        latest_mapped_version=latest_ver,
        latest_dirs_present=present,
        latest_dirs_changed=changed,
        unmapped_commits=unmapped,
        errors=tuple(errors),
    )


def check_sources(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> SourceCheckReport:
    reg = load_registry(registry_path)
    cfgs = load_sources_config(sources_path, registry_path=registry_path)
    items, seen = tuple(_check_one(c) for c in cfgs), {c.id for c in cfgs}
    by_ch: dict[Channel, set[Version]] = {"REL": set(), "BETA": set()}
    for c in cfgs:
        if c.id != cm.BETA_READABLE_SOURCE_ID:
            by_ch[c.channel].update((c.version,) if c.version else c.commits)
    rel_s, beta_s = ([v.label for v in sorted(by_ch[ch])] for ch in ("REL", "BETA"))
    lr = rel_s[-1] if rel_s else None
    prev_beta = beta_s[-2] if len(beta_s) >= 2 else (lr if beta_s else None)
    return SourceCheckReport(
        ok=all(i.ok for i in items),
        sources=items,
        unconfigured=tuple(sid for sid in reg.entries if sid not in seen),
        distinct_versions=len(rel_s) + len(beta_s),
        rel_versions=len(rel_s),
        beta_versions=len(beta_s),
        latest_rel=lr,
        previous_rel=rel_s[-2] if len(rel_s) >= 2 else None,
        latest_beta=beta_s[-1] if beta_s else None,
        previous_beta_base=prev_beta,
    )
