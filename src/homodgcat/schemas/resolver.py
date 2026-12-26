from __future__ import annotations

import contextlib
import gc
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.version import Version
from homodgcat.schemas import helpers
from homodgcat.schemas import loader as schema_loader
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.resolve_core import resolve_core_text_schemas
from homodgcat.schemas.resolve_dialogue import resolve_dialogue_schemas
from homodgcat.schemas.solver import ResolverEnv
from homodgcat.schemas.validator import validate_snapshot_schema
from homodgcat.sources import timeline as source_timeline
from homodgcat.sources.base import SnapshotReader, SourceError
from homodgcat.sources.git_reader import GitRepoSession, GitSnapshotReader

_CORE_SCHEMA_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
_CHECK_ERRORS = (schema_models.SchemaError, SourceError, OSError, KeyError, ValueError)

type _SchemaPair = tuple[schema_models.FieldMapping, schema_models.ResolutionReport]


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
class _ResolveJob:
    version: Version
    seq_idx: int
    version_label: str
    primary_spec: source_timeline.SnapshotReaderSpec
    config: schema_models.ResolverConfig | None
    include_dialogue: bool | None = None
    core_result: _SchemaPair | None = None
    preloaded_valid_hash_ints: tuple[int, ...] | None = None


@dataclass(frozen=True, slots=True)
class _PreparedResolver:
    snapshot: source_timeline.Snapshot
    version_label: str
    job: _ResolveJob | None


def _open_worker_primary(
    spec: source_timeline.SnapshotReaderSpec,
) -> SnapshotReader:
    if spec.kind == "git":
        session = helpers.get_worker_git_session(spec.path)
        return GitSnapshotReader(
            spec.path,
            spec.commit_sha,
            tree_paths=_CORE_SCHEMA_PATHS,
            session=session,
            verify=False,
        )
    sessions: dict[str, GitRepoSession] = {}
    return source_timeline.open_reader_from_spec(spec, sessions, tree_paths=_CORE_SCHEMA_PATHS)


def _resolve_worker(job: _ResolveJob) -> _SchemaPair:
    primary = _open_worker_primary(job.primary_spec)
    snapshot = source_timeline.Snapshot(
        job.version,
        job.seq_idx,
        primary,
        primary,
        False,
        job.version,
    )
    return resolve_snapshot_schema(
        snapshot,
        config=job.config,
        version_label=job.version_label,
        include_dialogue=job.include_dialogue,
        core_result=job.core_result,
        preloaded_valid_hash_ints=job.preloaded_valid_hash_ints,
    )


def _resolve_core_boot_worker(job: _ResolveJob) -> schema_models.CoreSchemaBootData:
    primary = _open_worker_primary(job.primary_spec)
    snapshot = source_timeline.Snapshot(
        job.version,
        job.seq_idx,
        primary,
        primary,
        False,
        job.version,
    )
    return resolve_snapshot_core_boot(snapshot, config=job.config, version_label=job.version_label)


def resolve_snapshot_schema(
    snapshot: source_timeline.Snapshot,
    *,
    config: schema_models.ResolverConfig | None = None,
    version_label: str | None = None,
    include_dialogue: bool | None = None,
    core_result: _SchemaPair | None = None,
    boot_data: schema_models.CoreSchemaBootData | None = None,
    preloaded_valid_hash_ints: Sequence[int] | None = None,
) -> _SchemaPair:
    cfg = config if config is not None else schema_models.ResolverConfig()
    snapshot = _narrow_snapshot(snapshot)
    channel = snapshot.version.channel
    if core_result is None and boot_data is not None:
        core_result = (boot_data.mapping, boot_data.report)
    if preloaded_valid_hash_ints is None and boot_data is not None and boot_data.valid_hash_ints:
        preloaded_valid_hash_ints = boot_data.valid_hash_ints
    preloaded_keys = set(preloaded_valid_hash_ints) if preloaded_valid_hash_ints else None
    want_dialogue_check = include_dialogue is not False and (
        include_dialogue is True or helpers.snapshot_has_dialogue_excel_sources(snapshot)
    )
    with (
        _suspend_gc(),
        helpers.SnapshotDataCache(snapshot, preloaded_textmap_keys=preloaded_keys) as cache,
    ):
        textmap_keys, textmap_lengths = cache.textmap_keys_and_lengths(
            include_lengths=want_dialogue_check
        )
        if not textmap_keys:
            raise schema_models.SchemaResolutionError(
                f"Snapshot {snapshot.version.label} has no numeric TextMap keys "
                "for schema resolution"
            )
        env = ResolverEnv(cache, textmap_keys, textmap_lengths, channel, cfg)
        if core_result is not None:
            env.sources_out.update(core_result[0].sources)
            env.diagnostics.extend(core_result[1].diagnostics)
        else:
            resolve_core_text_schemas(env)
        should_resolve_dialogue = (
            include_dialogue
            if include_dialogue is not None
            else (
                want_dialogue_check
                and cache.has_binoutput_group(schema_models.BINOUTPUT_TALK_GROUP)
                and cache.has_binoutput_group(schema_models.BINOUTPUT_QUEST_GROUP)
            )
        )
        if should_resolve_dialogue:
            resolve_dialogue_schemas(env)
        out_version = snapshot.version.label if version_label is None else version_label
        mapping = schema_models.FieldMapping(version=out_version, sources=env.sources_out)
        validate_snapshot_schema(
            snapshot,
            mapping,
            config=cfg,
            include_dialogue=should_resolve_dialogue,
            cache=cache,
            skip_core_validation=core_result is not None,
        )
        return mapping, schema_models.ResolutionReport(
            version=out_version, diagnostics=tuple(env.diagnostics)
        )


def resolve_snapshot_core_schema(
    snapshot: source_timeline.Snapshot,
    *,
    config: schema_models.ResolverConfig | None = None,
    version_label: str | None = None,
) -> _SchemaPair:
    return resolve_snapshot_schema(
        snapshot,
        config=config,
        version_label=version_label,
        include_dialogue=False,
    )


def resolve_snapshot_core_boot(
    snapshot: source_timeline.Snapshot,
    *,
    config: schema_models.ResolverConfig | None = None,
    version_label: str | None = None,
) -> schema_models.CoreSchemaBootData:
    cfg = config if config is not None else schema_models.ResolverConfig()
    snapshot = _narrow_snapshot(snapshot)
    channel = snapshot.version.channel
    with _suspend_gc(), helpers.SnapshotDataCache(snapshot) as cache:
        textmap_keys, textmap_lengths = cache.textmap_keys_and_lengths(
            include_lengths=False, retain_locale_maps=True
        )
        if not textmap_keys:
            raise schema_models.SchemaResolutionError(
                f"Snapshot {snapshot.version.label} has no numeric TextMap keys "
                "for schema resolution"
            )
        env = ResolverEnv(cache, textmap_keys, textmap_lengths, channel, cfg)
        resolve_core_text_schemas(env)
        out_version = snapshot.version.label if version_label is None else version_label
        mapping = schema_models.FieldMapping(version=out_version, sources=env.sources_out)
        validate_snapshot_schema(
            snapshot,
            mapping,
            config=cfg,
            include_dialogue=False,
            cache=cache,
        )
        report = schema_models.ResolutionReport(
            version=out_version, diagnostics=tuple(env.diagnostics)
        )
        return cache.extract_core_boot_data(mapping, report)


def _narrow_snapshot(snapshot: source_timeline.Snapshot) -> source_timeline.Snapshot:
    narrow = source_timeline.narrow_reader(snapshot.primary_reader, _CORE_SCHEMA_PATHS)
    if narrow is not snapshot.primary_reader:
        return replace(snapshot, primary_reader=narrow)
    return snapshot


def _resolve_narrow(
    item: _PreparedResolver,
    config: schema_models.ResolverConfig | None,
    *,
    include_dialogue: bool | None = None,
    core_result: _SchemaPair | None = None,
    boot_data: schema_models.CoreSchemaBootData | None = None,
) -> _SchemaPair:
    return resolve_snapshot_schema(
        _narrow_snapshot(item.snapshot),
        config=config,
        version_label=item.version_label,
        include_dialogue=include_dialogue,
        core_result=core_result,
        boot_data=boot_data,
    )


def _resolve_core_boot_narrow(
    item: _PreparedResolver, config: schema_models.ResolverConfig | None
) -> schema_models.CoreSchemaBootData:
    return resolve_snapshot_core_boot(
        _narrow_snapshot(item.snapshot),
        config=config,
        version_label=item.version_label,
    )


def active_schema_snapshots(
    timeline: source_timeline.SnapshotTimeline,
) -> tuple[source_timeline.Snapshot, ...]:
    candidates: list[source_timeline.Snapshot] = []
    if timeline.previous_rel is not None:
        candidates.append(timeline.previous_rel)
    candidates.append(timeline.latest_rel)
    if timeline.latest_beta is not None:
        candidates.append(timeline.latest_beta)
    by_label: dict[str, source_timeline.Snapshot] = {}
    for snapshot in candidates:
        by_label[schema_loader.mapping_version_label(snapshot.version)] = snapshot
    return tuple(by_label.values())


def _prepare_jobs(
    snapshots: Sequence[source_timeline.Snapshot],
    *,
    config: schema_models.ResolverConfig | None,
    include_dialogue: bool | None = None,
    core_results: Mapping[str, _SchemaPair] | None = None,
    core_boot: Mapping[str, schema_models.CoreSchemaBootData] | None = None,
) -> list[_PreparedResolver]:
    prepared: list[_PreparedResolver] = []
    for snapshot in snapshots:
        version_label = schema_loader.mapping_version_label(snapshot.version)
        primary_spec = source_timeline.reader_to_spec(snapshot.primary_reader)
        boot = core_boot.get(version_label) if core_boot is not None else None
        core_result = (
            core_results.get(version_label)
            if core_results is not None
            else ((boot.mapping, boot.report) if boot is not None else None)
        )
        valid_hashes = boot.valid_hash_ints if boot is not None and boot.valid_hash_ints else None
        job = (
            _ResolveJob(
                snapshot.version,
                snapshot.seq_idx,
                version_label,
                primary_spec,
                config,
                include_dialogue=include_dialogue,
                core_result=core_result,
                preloaded_valid_hash_ints=valid_hashes,
            )
            if primary_spec is not None
            else None
        )
        prepared.append(_PreparedResolver(snapshot, version_label, job))
    return prepared


def _execute_prepared[T](
    prepared: Sequence[_PreparedResolver],
    *,
    worker_fn: Callable[[_ResolveJob], T],
    local_fn: Callable[[_PreparedResolver], T],
    max_workers: int | None,
    executor: ProcessPoolExecutor | None,
) -> list[T]:
    jobs = [item.job for item in prepared if item.job is not None]
    if len(jobs) < 2 or len(jobs) != len(prepared):
        return [local_fn(item) for item in prepared]
    local_idx = len(prepared) - 1
    worker_indices = [idx for idx in range(len(prepared)) if idx != local_idx]
    if executor is not None:
        futures = {idx: executor.submit(worker_fn, jobs[idx]) for idx in worker_indices}
        by_idx: dict[int, T] = {local_idx: local_fn(prepared[local_idx])}
        by_idx.update({idx: future.result() for idx, future in futures.items()})
        return [by_idx[idx] for idx in range(len(prepared))]
    schema_workers = resolve_build_concurrency(max_workers).schema_workers
    spawn_cap = min(len(worker_indices), max(0, schema_workers - 1))
    if spawn_cap < 1:
        return [local_fn(item) for item in prepared]
    with spawn_executor(spawn_cap) as owned_executor:
        futures = {idx: owned_executor.submit(worker_fn, jobs[idx]) for idx in worker_indices}
        by_idx = {local_idx: local_fn(prepared[local_idx])}
        by_idx.update({idx: future.result() for idx, future in futures.items()})
    return [by_idx[idx] for idx in range(len(prepared))]


def resolve_active_schemas(
    timeline: source_timeline.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: schema_models.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[source_timeline.Snapshot] | None = None,
    core_results: Mapping[str, _SchemaPair] | None = None,
    core_boot: Mapping[str, schema_models.CoreSchemaBootData] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, _SchemaPair]:
    target_snapshots = active_schema_snapshots(timeline) if snapshots is None else tuple(snapshots)
    prepared = _prepare_jobs(
        target_snapshots,
        config=config,
        include_dialogue=None,
        core_results=core_results,
        core_boot=core_boot,
    )
    pairs = _execute_prepared(
        prepared,
        worker_fn=_resolve_worker,
        local_fn=lambda item: _resolve_narrow(
            item,
            config,
            core_result=(
                core_results.get(item.version_label) if core_results is not None else None
            ),
            boot_data=(core_boot.get(item.version_label) if core_boot is not None else None),
        ),
        max_workers=max_workers,
        executor=executor,
    )
    results: dict[str, _SchemaPair] = {}
    for item, (mapping, report) in zip(prepared, pairs, strict=True):
        results[item.version_label] = (mapping, report)
        if out_dir is not None:
            schema_loader.save_field_mapping(
                mapping, out_dir / schema_loader.mapping_filename_for_version(item.snapshot.version)
            )
    return results


def resolve_core_active_schemas(
    timeline: source_timeline.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: schema_models.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[source_timeline.Snapshot] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, _SchemaPair]:
    target_snapshots = active_schema_snapshots(timeline) if snapshots is None else tuple(snapshots)
    prepared = _prepare_jobs(
        target_snapshots,
        config=config,
        include_dialogue=False,
    )
    pairs = _execute_prepared(
        prepared,
        worker_fn=_resolve_worker,
        local_fn=lambda item: _resolve_narrow(item, config, include_dialogue=False),
        max_workers=max_workers,
        executor=executor,
    )
    results: dict[str, _SchemaPair] = {}
    for item, (mapping, report) in zip(prepared, pairs, strict=True):
        results[item.version_label] = (mapping, report)
        if out_dir is not None:
            schema_loader.save_field_mapping(
                mapping, out_dir / schema_loader.mapping_filename_for_version(item.snapshot.version)
            )
    return results


def resolve_core_active_schemas_with_boot(
    timeline: source_timeline.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: schema_models.ResolverConfig | None = None,
    max_workers: int | None = None,
    snapshots: Sequence[source_timeline.Snapshot] | None = None,
    executor: ProcessPoolExecutor | None = None,
) -> dict[str, schema_models.CoreSchemaBootData]:
    target_snapshots = active_schema_snapshots(timeline) if snapshots is None else tuple(snapshots)
    prepared = _prepare_jobs(
        target_snapshots,
        config=config,
        include_dialogue=False,
    )
    items = _execute_prepared(
        prepared,
        worker_fn=_resolve_core_boot_worker,
        local_fn=lambda item: _resolve_core_boot_narrow(item, config),
        max_workers=max_workers,
        executor=executor,
    )
    results: dict[str, schema_models.CoreSchemaBootData] = {}
    for item, boot_data in zip(prepared, items, strict=True):
        results[item.version_label] = boot_data
        if out_dir is not None:
            schema_loader.save_field_mapping(
                boot_data.mapping,
                out_dir / schema_loader.mapping_filename_for_version(item.snapshot.version),
            )
    return results


def _collect_check_items(
    prepared: Sequence[_PreparedResolver],
    getters: Sequence[Callable[[], _SchemaPair]],
    include_diagnostics: bool,
) -> tuple[schema_models.SchemaCheckItem, ...]:
    items: list[schema_models.SchemaCheckItem] = []
    for item, get_result in zip(prepared, getters, strict=True):
        snapshot_version, mapping_version = item.snapshot.version.label, item.version_label
        try:
            mapping, report = get_result()
        except _CHECK_ERRORS as exc:
            items.append(
                schema_models.SchemaCheckItem(
                    snapshot_version=snapshot_version,
                    mapping_version=mapping_version,
                    ok=False,
                    error=str(exc),
                )
            )
            continue
        tiers = Counter(diag.tier for diag in report.diagnostics if diag.tier is not None)
        items.append(
            schema_models.SchemaCheckItem(
                snapshot_version=snapshot_version,
                mapping_version=mapping_version,
                ok=True,
                tables=len(mapping.sources),
                fields=len(report.diagnostics),
                tiers={str(tier): int(count) for tier, count in sorted(tiers.items())},
                diagnostics=report.diagnostics if include_diagnostics else (),
            )
        )
    return tuple(items)


def check_active_schemas(
    timeline: source_timeline.SnapshotTimeline,
    *,
    config: schema_models.ResolverConfig | None = None,
    include_diagnostics: bool = False,
    max_workers: int | None = None,
) -> schema_models.SchemaCheckReport:
    schema_workers = resolve_build_concurrency(max_workers).schema_workers
    prepared = _prepare_jobs(active_schema_snapshots(timeline), config=config)
    jobs = [item.job for item in prepared if item.job is not None]
    spawn_cap = min(max(0, len(jobs) - 1), max(0, schema_workers - 1))
    if spawn_cap >= 1 and len(jobs) >= 2 and len(jobs) == len(prepared):
        local_idx = len(prepared) - 1
        with spawn_executor(spawn_cap) as executor:
            futures = {
                idx: executor.submit(_resolve_worker, jobs[idx])
                for idx in range(len(prepared))
                if idx != local_idx
            }
            local_item = prepared[local_idx]
            try:
                local_pair: _SchemaPair | None = _resolve_narrow(local_item, config)
                local_err: BaseException | None = None
            except _CHECK_ERRORS as exc:
                local_pair = None
                local_err = exc

            def _get_local() -> _SchemaPair:
                if local_err is not None:
                    raise local_err
                assert local_pair is not None
                return local_pair

            getters: list[Callable[[], _SchemaPair]] = [
                _get_local if idx == local_idx else futures[idx].result
                for idx in range(len(prepared))
            ]
            items = _collect_check_items(prepared, getters, include_diagnostics)
    else:
        getters = [
            partial(
                resolve_snapshot_schema,
                item.snapshot,
                config=config,
                version_label=item.version_label,
            )
            for item in prepared
        ]
        items = _collect_check_items(prepared, getters, include_diagnostics)
    return schema_models.SchemaCheckReport(
        ok=bool(items) and all(item.ok for item in items), snapshots=items
    )
