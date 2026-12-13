from __future__ import annotations

import contextlib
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
from homodgcat.schemas.resolve_dialogue import resolve_rel_dialogue_schemas
from homodgcat.schemas.solver import ResolverEnv
from homodgcat.schemas.validator import validate_snapshot_schema
from homodgcat.sources import timeline as source_timeline
from homodgcat.sources.base import DIALOGUE_TREE_PATHS, SourceError

_REL_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput", *DIALOGUE_TREE_PATHS)
_BETA_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
_CHECK_ERRORS = (schema_models.SchemaError, SourceError, OSError, KeyError, ValueError)


@dataclass(frozen=True, slots=True)
class _ResolveJob:
    version: Version
    seq_idx: int
    version_label: str
    primary_spec: source_timeline.SnapshotReaderSpec
    dialogue_spec: source_timeline.SnapshotReaderSpec | None
    overrides: schema_models.FieldMapping | None
    config: schema_models.ResolverConfig | None


@dataclass(frozen=True, slots=True)
class _PreparedResolver:
    snapshot: source_timeline.Snapshot
    version_label: str
    overrides: schema_models.FieldMapping | None
    job: _ResolveJob | None


def _resolve_worker(
    job: _ResolveJob,
) -> tuple[schema_models.FieldMapping, schema_models.ResolutionReport]:
    paths = _REL_PATHS if job.version.channel == "REL" else _BETA_PATHS
    with source_timeline.git_sessions() as sessions:
        primary = source_timeline.open_reader_from_spec(
            job.primary_spec, sessions, tree_paths=paths
        )
        dialogue_reader = (
            source_timeline.open_reader_from_spec(
                job.dialogue_spec, sessions, tree_paths=DIALOGUE_TREE_PATHS
            )
            if job.dialogue_spec
            else primary
        )
        snapshot = source_timeline.Snapshot(
            job.version,
            job.seq_idx,
            primary,
            primary,
            False,
            job.version,
            dialogue_reader=dialogue_reader,
        )
        return resolve_snapshot_schema(
            snapshot, overrides=job.overrides, config=job.config, version_label=job.version_label
        )


def resolve_snapshot_schema(
    snapshot: source_timeline.Snapshot,
    *,
    overrides: schema_models.FieldMapping | None = None,
    config: schema_models.ResolverConfig | None = None,
    version_label: str | None = None,
    include_dialogue: bool | None = None,
) -> tuple[schema_models.FieldMapping, schema_models.ResolutionReport]:
    cfg = config if config is not None else schema_models.ResolverConfig()
    channel = snapshot.version.channel
    should_resolve_dialogue = (
        include_dialogue
        if include_dialogue is not None
        else (channel == "REL" and helpers.snapshot_has_dialogue_sources(snapshot))
    )
    cache = helpers.SnapshotDataCache(snapshot)
    textmap_keys, textmap_lengths = cache.textmap_keys_and_lengths(
        include_lengths=should_resolve_dialogue
    )
    if not textmap_keys:
        raise schema_models.SchemaResolutionError(
            f"Snapshot {snapshot.version.label} has no numeric TextMap keys for schema resolution"
        )
    env = ResolverEnv(cache, textmap_keys, textmap_lengths, channel, overrides, cfg)
    resolve_core_text_schemas(env)
    if should_resolve_dialogue:
        resolve_rel_dialogue_schemas(env)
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
    if snapshot.dialogue_reader is None:
        narrow = source_timeline.narrow_reader(
            snapshot.primary_reader,
            _REL_PATHS if snapshot.version.channel == "REL" else _BETA_PATHS,
        )
        if narrow is not snapshot.primary_reader:
            snapshot = replace(snapshot, primary_reader=narrow, dialogue_reader=narrow)
    return resolve_snapshot_schema(
        snapshot, overrides=item.overrides, config=config, version_label=item.version_label
    )


def _prepare_jobs(
    timeline: source_timeline.SnapshotTimeline,
    *,
    overrides_dir: Path | None,
    config: schema_models.ResolverConfig | None,
) -> list[_PreparedResolver]:
    prepared: list[_PreparedResolver] = []
    for snapshot in timeline.active_schema_snapshots():
        version_label = schema_loader.mapping_version_label(snapshot.version)
        overrides: schema_models.FieldMapping | None = None
        if overrides_dir is not None:
            with contextlib.suppress(FileNotFoundError):
                overrides = schema_loader.load_mapping_for_version(overrides_dir, snapshot.version)
        primary_spec = source_timeline.reader_to_spec(snapshot.primary_reader)
        has_separate_dialogue = (
            snapshot.dialogue_reader is not None
            and snapshot.dialogue_reader is not snapshot.primary_reader
        )
        dialogue_spec = (
            source_timeline.reader_to_spec(snapshot.dialogue_reader)
            if has_separate_dialogue and snapshot.dialogue_reader
            else None
        )
        job = (
            _ResolveJob(
                snapshot.version,
                snapshot.seq_idx,
                version_label,
                primary_spec,
                dialogue_spec,
                overrides,
                config,
            )
            if primary_spec is not None and (not has_separate_dialogue or dialogue_spec is not None)
            else None
        )
        prepared.append(_PreparedResolver(snapshot, version_label, overrides, job))
    return prepared


def resolve_active_schemas(
    timeline: source_timeline.SnapshotTimeline,
    *,
    out_dir: Path | None = None,
    overrides_dir: Path | None = None,
    config: schema_models.ResolverConfig | None = None,
    max_workers: int | None = None,
) -> dict[str, tuple[schema_models.FieldMapping, schema_models.ResolutionReport]]:
    schema_workers = resolve_build_concurrency(max_workers).schema_workers
    prepared = _prepare_jobs(timeline, overrides_dir=overrides_dir, config=config)
    jobs = [item.job for item in prepared if item.job is not None]
    spawn_cap = min(2, max(0, schema_workers - 1))
    if spawn_cap >= 1 and len(jobs) >= 2 and len(jobs) == len(prepared):
        local_idx = max(
            range(len(prepared)),
            key=lambda idx: (prepared[idx].snapshot.version.channel == "REL", idx),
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
    prepared = _prepare_jobs(timeline, overrides_dir=None, config=config)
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
