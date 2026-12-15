from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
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
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SourceError

_SCHEMA_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput", *DIALOGUE_TREE_PATHS)
_CHECK_ERRORS = (schema_models.SchemaError, SourceError, OSError, KeyError, ValueError)


@dataclass(frozen=True, slots=True)
class _ResolveJob:
    version: Version
    seq_idx: int
    version_label: str
    primary_spec: source_timeline.SnapshotReaderSpec
    config: schema_models.ResolverConfig | None


@dataclass(frozen=True, slots=True)
class _PreparedResolver:
    snapshot: source_timeline.Snapshot
    version_label: str
    job: _ResolveJob | None


def _resolve_worker(
    job: _ResolveJob,
) -> tuple[schema_models.FieldMapping, schema_models.ResolutionReport]:
    with source_timeline.git_sessions() as sessions:
        primary = source_timeline.open_reader_from_spec(
            job.primary_spec, sessions, tree_paths=_SCHEMA_PATHS
        )
        snapshot = source_timeline.Snapshot(
            job.version,
            job.seq_idx,
            primary,
            primary,
            False,
            job.version,
        )
        return resolve_snapshot_schema(snapshot, config=job.config, version_label=job.version_label)


def resolve_snapshot_schema(
    snapshot: source_timeline.Snapshot,
    *,
    config: schema_models.ResolverConfig | None = None,
    version_label: str | None = None,
    include_dialogue: bool | None = None,
) -> tuple[schema_models.FieldMapping, schema_models.ResolutionReport]:
    cfg = config if config is not None else schema_models.ResolverConfig()
    channel = snapshot.version.channel
    should_resolve_dialogue = (
        include_dialogue
        if include_dialogue is not None
        else helpers.snapshot_has_dialogue_sources(snapshot)
    )
    cache = helpers.SnapshotDataCache(snapshot)
    textmap_keys, textmap_lengths = cache.textmap_keys_and_lengths(
        include_lengths=should_resolve_dialogue
    )
    if not textmap_keys:
        raise schema_models.SchemaResolutionError(
            f"Snapshot {snapshot.version.label} has no numeric TextMap keys for schema resolution"
        )
    env = ResolverEnv(cache, textmap_keys, textmap_lengths, channel, cfg)
    resolve_core_text_schemas(env)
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
    )
    return mapping, schema_models.ResolutionReport(
        version=out_version, diagnostics=tuple(env.diagnostics)
    )


def _resolve_narrow(
    item: _PreparedResolver, config: schema_models.ResolverConfig | None
) -> tuple[schema_models.FieldMapping, schema_models.ResolutionReport]:
    snapshot = item.snapshot
    narrow = source_timeline.narrow_reader(snapshot.primary_reader, _SCHEMA_PATHS)
    if narrow is not snapshot.primary_reader:
        snapshot = replace(snapshot, primary_reader=narrow)
    return resolve_snapshot_schema(snapshot, config=config, version_label=item.version_label)


def active_schema_snapshots(
    timeline: source_timeline.SnapshotTimeline,
) -> tuple[source_timeline.Snapshot, ...]:
    candidates: list[source_timeline.Snapshot] = []
    if timeline.previous_rel is not None:
        candidates.append(timeline.previous_rel)
    candidates.append(timeline.latest_rel)
    if timeline.latest_beta is not None:
        if helpers.snapshot_has_dialogue_sources(timeline.latest_beta):
            for prev_beta in reversed(timeline.beta_snapshots[:-1]):
                if helpers.snapshot_has_dialogue_sources(prev_beta):
                    candidates.append(prev_beta)
                    break
        candidates.append(timeline.latest_beta)
    by_label: dict[str, source_timeline.Snapshot] = {}
    for snapshot in candidates:
        by_label[schema_loader.mapping_version_label(snapshot.version)] = snapshot
    return tuple(by_label.values())


def _prepare_jobs(
    timeline: source_timeline.SnapshotTimeline,
    *,
    config: schema_models.ResolverConfig | None,
) -> list[_PreparedResolver]:
    prepared: list[_PreparedResolver] = []
    for snapshot in active_schema_snapshots(timeline):
        version_label = schema_loader.mapping_version_label(snapshot.version)
        primary_spec = source_timeline.reader_to_spec(snapshot.primary_reader)
        job = (
            _ResolveJob(
                snapshot.version,
                snapshot.seq_idx,
                version_label,
                primary_spec,
                config,
            )
            if primary_spec is not None
            else None
        )
        prepared.append(_PreparedResolver(snapshot, version_label, job))
    return prepared


def resolve_active_schemas(
    timeline: source_timeline.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    config: schema_models.ResolverConfig | None = None,
    max_workers: int | None = None,
) -> dict[str, tuple[schema_models.FieldMapping, schema_models.ResolutionReport]]:
    schema_workers = resolve_build_concurrency(max_workers).schema_workers
    prepared = _prepare_jobs(timeline, config=config)
    jobs = [item.job for item in prepared if item.job is not None]
    spawn_cap = min(2, max(0, schema_workers - 1))
    if spawn_cap >= 1 and len(jobs) >= 2 and len(jobs) == len(prepared):
        local_idx = max(
            range(len(prepared)),
            key=lambda idx: (helpers.snapshot_has_dialogue_sources(prepared[idx].snapshot), idx),
        )
        worker_indices = [idx for idx in range(len(prepared)) if idx != local_idx]
        with spawn_executor(min(spawn_cap, len(worker_indices))) as executor:
            futures = {idx: executor.submit(_resolve_worker, jobs[idx]) for idx in worker_indices}
            by_idx = {local_idx: _resolve_narrow(prepared[local_idx], config)}
            by_idx.update({idx: future.result() for idx, future in futures.items()})
        pairs = [by_idx[idx] for idx in range(len(prepared))]
    else:
        pairs = [_resolve_narrow(item, config) for item in prepared]

    results: dict[str, tuple[schema_models.FieldMapping, schema_models.ResolutionReport]] = {}
    for item, (mapping, report) in zip(prepared, pairs, strict=True):
        results[item.version_label] = (mapping, report)
        if out_dir is not None:
            schema_loader.save_field_mapping(
                mapping, out_dir / schema_loader.mapping_filename_for_version(item.snapshot.version)
            )
    return results


def _collect_check_items(
    prepared: Sequence[_PreparedResolver],
    getters: Sequence[
        Callable[[], tuple[schema_models.FieldMapping, schema_models.ResolutionReport]]
    ],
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
    prepared = _prepare_jobs(timeline, config=config)
    jobs = [item.job for item in prepared if item.job is not None]
    if schema_workers > 1 and len(jobs) >= 2 and len(jobs) == len(prepared):
        with spawn_executor(min(schema_workers, len(jobs))) as executor:
            futures = [executor.submit(_resolve_worker, job) for job in jobs]
            items = _collect_check_items(
                prepared, [future.result for future in futures], include_diagnostics
            )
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
