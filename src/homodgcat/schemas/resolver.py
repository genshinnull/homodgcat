from __future__ import annotations

import contextlib
import gc
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.version import Version
from homodgcat.schemas import helpers as hp
from homodgcat.schemas import loader as sl
from homodgcat.schemas import models as sm
from homodgcat.schemas.resolve_core import resolve_core_text_schemas
from homodgcat.schemas.resolve_dialogue import resolve_dialogue_schemas
from homodgcat.schemas.solver import ResolverEnv
from homodgcat.schemas.validator import validate_snapshot_schema
from homodgcat.sources import timeline as tl
from homodgcat.sources.base import SourceError
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader

_CORE_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
_CHECK_ERRORS = (sm.SchemaError, SourceError, OSError, KeyError, ValueError)
type _SchemaPair = tuple[sm.FieldMapping, sm.ResolutionReport]


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


@dataclass(frozen=True, slots=True)
class _Job:
    label: str
    cfg: sm.ResolverConfig | None = None
    inc_dlg: bool | None = None
    core_res: _SchemaPair | None = None
    hashes: tuple[int, ...] | None = None
    inc_diag: bool = False
    version: Version | None = None
    seq_idx: int = 0
    ps: tl.SnapshotReaderSpec | None = None


def _job_snap(j: _Job) -> tl.Snapshot:
    assert j.version is not None and j.ps is not None
    ps = j.ps
    if ps.kind == "git":
        sess = hp.get_worker_git_session(ps.path)
        primary = GitSnapshotReader(
            ps.path, ps.commit_sha, tree_paths=_CORE_PATHS, session=sess, verify=False
        )
    else:
        primary = tl.open_reader_from_spec(ps, dict[str, GitRepoSession](), tree_paths=_CORE_PATHS)
    return tl.Snapshot(j.version, j.seq_idx, primary, primary, False, j.version)


def _worker[T](fn: Callable[[tl.Snapshot, _Job], T], j: _Job) -> T:
    return fn(_job_snap(j), j)


def _narrow(snap: tl.Snapshot) -> tl.Snapshot:
    n = tl.narrow_reader(snap.primary_reader, _CORE_PATHS)
    return snap if n is snap.primary_reader else replace(snap, primary_reader=n)


def _resolve_in_cache(
    cache: hp.SnapshotDataCache,
    snap: tl.Snapshot,
    cfg: sm.ResolverConfig,
    label: str | None,
    inc_dlg: bool | None,
    core_res: _SchemaPair | None,
    retain_loc: bool,
) -> _SchemaPair:
    want_dlg = inc_dlg is not False and (
        inc_dlg is True or hp.snapshot_has_dialogue_excel_sources(snap)
    )
    tm_keys, tm_lens = cache.textmap_keys_and_lengths(
        include_lengths=want_dlg, retain_locale_maps=retain_loc
    )
    if not tm_keys:
        raise sm.SchemaResolutionError(f"Snapshot {snap.version.label} has no numeric TextMap keys")
    env = ResolverEnv(cache, tm_keys, tm_lens, snap.version.channel, cfg)
    if core_res is not None:
        env.sources_out.update(core_res[0].sources)
        env.diagnostics.extend(core_res[1].diagnostics)
    else:
        resolve_core_text_schemas(env)
    has_bo = cache.has_binoutput_group
    do_dlg = (
        inc_dlg
        if inc_dlg is not None
        else (want_dlg and has_bo(sm.BINOUTPUT_TALK_GROUP) and has_bo(sm.BINOUTPUT_QUEST_GROUP))
    )
    if do_dlg:
        resolve_dialogue_schemas(env)
    out_ver = snap.version.label if label is None else label
    mapping = sm.FieldMapping(version=out_ver, sources=env.sources_out)
    skip_core = core_res is not None
    validate_snapshot_schema(
        snap,
        mapping,
        config=cfg,
        include_dialogue=do_dlg,
        cache=cache,
        skip_core_validation=skip_core,
    )
    return mapping, sm.ResolutionReport(version=out_ver, diagnostics=tuple(env.diagnostics))


def resolve_snapshot_schema(
    snapshot: tl.Snapshot,
    *,
    config: sm.ResolverConfig | None = None,
    version_label: str | None = None,
    include_dialogue: bool | None = None,
    core_result: _SchemaPair | None = None,
    boot_data: sm.CoreSchemaBootData | None = None,
    preloaded_valid_hash_ints: Sequence[int] | None = None,
) -> _SchemaPair:
    cfg, snap = config or sm.ResolverConfig(), _narrow(snapshot)
    if core_result is None and boot_data is not None:
        core_result = (boot_data.mapping, boot_data.report)
    if preloaded_valid_hash_ints is None and boot_data is not None and boot_data.valid_hash_ints:
        preloaded_valid_hash_ints = boot_data.valid_hash_ints
    pre = set(preloaded_valid_hash_ints) if preloaded_valid_hash_ints else None
    with _suspend_gc(), hp.SnapshotDataCache(snap, preloaded_textmap_keys=pre) as cache:
        return _resolve_in_cache(
            cache, snap, cfg, version_label, include_dialogue, core_result, False
        )


def resolve_snapshot_core_schema(
    snapshot: tl.Snapshot,
    *,
    config: sm.ResolverConfig | None = None,
    version_label: str | None = None,
) -> _SchemaPair:
    return resolve_snapshot_schema(
        snapshot, config=config, version_label=version_label, include_dialogue=False
    )


def _run_resolve(snap: tl.Snapshot, j: _Job) -> _SchemaPair:
    return resolve_snapshot_schema(
        snap,
        config=j.cfg,
        version_label=j.label,
        include_dialogue=j.inc_dlg,
        core_result=j.core_res,
        preloaded_valid_hash_ints=j.hashes,
    )


def _run_boot(snap: tl.Snapshot, j: _Job) -> sm.CoreSchemaBootData:
    cfg, snap = j.cfg or sm.ResolverConfig(), _narrow(snap)
    with _suspend_gc(), hp.SnapshotDataCache(snap) as cache:
        return cache.extract_core_boot_data(
            *_resolve_in_cache(cache, snap, cfg, j.label, False, None, True)
        )


def _run_check(snap: tl.Snapshot, j: _Job) -> sm.SchemaCheckItem:
    sv = snap.version.label
    try:
        mapping, report = _run_resolve(snap, j)
    except _CHECK_ERRORS as exc:
        return sm.SchemaCheckItem(
            snapshot_version=sv, mapping_version=j.label, ok=False, error=str(exc)
        )
    tiers = Counter(d.tier for d in report.diagnostics if d.tier is not None)
    return sm.SchemaCheckItem(
        snapshot_version=sv,
        mapping_version=j.label,
        ok=True,
        tables=len(mapping.sources),
        fields=len(report.diagnostics),
        tiers={str(t): int(c) for t, c in sorted(tiers.items())},
        diagnostics=report.diagnostics if j.inc_diag else (),
    )


def active_schema_snapshots(timeline: tl.SnapshotTimeline) -> tuple[tl.Snapshot, ...]:
    by_lbl = {sl.mapping_version_label(s.version): s for s in timeline.active_schema_snapshots()}
    return tuple(by_lbl.values())


def _exec[T](
    timeline: tl.SnapshotTimeline,
    snaps: Sequence[tl.Snapshot] | None,
    fn: Callable[[tl.Snapshot, _Job], T],
    *,
    cfg: sm.ResolverConfig | None = None,
    max_w: int | None = None,
    ex: ProcessPoolExecutor | None = None,
    inc_dlg: bool | None = None,
    cr_map: Mapping[str, _SchemaPair] | None = None,
    boot_map: Mapping[str, sm.CoreSchemaBootData] | None = None,
    inc_diag: bool = False,
) -> list[tuple[tl.Snapshot, str, T]]:
    target = active_schema_snapshots(timeline) if snaps is None else tuple(snaps)
    prep: list[tuple[tl.Snapshot, _Job]] = []
    for s in target:
        lbl = sl.mapping_version_label(s.version)
        boot = boot_map.get(lbl) if boot_map is not None else None
        cr = cr_map.get(lbl) if cr_map else ((boot.mapping, boot.report) if boot else None)
        vh = boot.valid_hash_ints if boot and boot.valid_hash_ints else None
        ps = tl.reader_to_spec(s.primary_reader)
        prep.append((s, _Job(lbl, cfg, inc_dlg, cr, vh, inc_diag, s.version, s.seq_idx, ps)))
    n = len(prep)
    w_cap = resolve_build_concurrency(max_w).schema_workers - 1
    cap = n - 1 if ex is not None else min(n - 1, max(0, w_cap))
    if n < 2 or not all(j.ps is not None for _, j in prep) or cap < 1:
        vals = [fn(s, j) for s, j in prep]
    else:
        li = n - 1
        ctx = contextlib.nullcontext(ex) if ex is not None else spawn_executor(cap)
        with ctx as pool:
            futs = {i: pool.submit(_worker, fn, prep[i][1]) for i in range(li)}
            by_i: dict[int, T] = {li: fn(*prep[li])}
            by_i.update({i: f.result() for i, f in futs.items()})
        vals = [by_i[i] for i in range(n)]
    return [(s, j.label, v) for (s, j), v in zip(prep, vals, strict=True)]


def _save[T: (_SchemaPair, sm.CoreSchemaBootData)](
    rows: Sequence[tuple[tl.Snapshot, str, T]], out_dir: Path | None
) -> dict[str, T]:
    out: dict[str, T] = {}
    for snap, lbl, val in rows:
        out[lbl] = val
        if out_dir is not None:
            m = val.mapping if isinstance(val, sm.CoreSchemaBootData) else val[0]
            sl.save_field_mapping(m, out_dir / sl.mapping_filename_for_version(snap.version))
    return out


def resolve_active_schemas(
    timeline: tl.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: sm.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[tl.Snapshot] | None = None,
    core_results: Mapping[str, _SchemaPair] | None = None,
    core_boot: Mapping[str, sm.CoreSchemaBootData] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, _SchemaPair]:
    rows = _exec(
        timeline,
        snapshots,
        _run_resolve,
        cfg=config,
        max_w=max_workers,
        ex=executor,
        cr_map=core_results,
        boot_map=core_boot,
    )
    return _save(rows, out_dir)


def resolve_core_active_schemas(
    timeline: tl.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: sm.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[tl.Snapshot] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, _SchemaPair]:
    rows = _exec(
        timeline, snapshots, _run_resolve, cfg=config, max_w=max_workers, ex=executor, inc_dlg=False
    )
    return _save(rows, out_dir)


def resolve_core_active_schemas_with_boot(
    timeline: tl.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: sm.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[tl.Snapshot] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, sm.CoreSchemaBootData]:
    rows = _exec(
        timeline, snapshots, _run_boot, cfg=config, max_w=max_workers, ex=executor, inc_dlg=False
    )
    return _save(rows, out_dir)


def check_active_schemas(
    timeline: tl.SnapshotTimeline,
    *,
    config: sm.ResolverConfig | None = None,
    include_diagnostics: bool = False,
    max_workers: int | None = None,
) -> sm.SchemaCheckReport:
    rows = _exec(
        timeline, None, _run_check, cfg=config, max_w=max_workers, inc_diag=include_diagnostics
    )
    items = tuple(item for _, _, item in rows)
    return sm.SchemaCheckReport(ok=bool(items) and all(i.ok for i in items), snapshots=items)
