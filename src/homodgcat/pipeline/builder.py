from __future__ import annotations

import contextlib
import gc
import multiprocessing
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import msgspec

from homodgcat.bundle import manifest as mf
from homodgcat.bundle import models as bm
from homodgcat.bundle.archive import replace_dir, stage_bundle_archive
from homodgcat.config import models as cm
from homodgcat.config.loader import load_substitutions
from homodgcat.core.codec import dump_msgpack, load_msgpack, staging_path
from homodgcat.core.logging import configure_worker_logging, current_log_level, spawn_executor
from homodgcat.core.resources import (
    BuildConcurrency,
    detect_memory_bytes,
    resolve_build_concurrency,
)
from homodgcat.core.types import CHANNELS, Channel, Locale, TextSource
from homodgcat.core.version import Version, format_version, parse_version
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue.assembler import patch_preassembled_dialogue_result
from homodgcat.dialogue.models import (
    DialogueBaselineSnapshot,
    DialogueBuildResult,
    DialogueExtractionState,
    DialogueSnapshotSpec,
    MultiChannelDialogueSpecs,
)
from homodgcat.pipeline import index_stream
from homodgcat.pipeline import sqlite_writer as sw
from homodgcat.pipeline.tantivy_writer import (
    OverlappedTantivySession,
    build_tantivy_indexes,
    start_overlapped_tantivy,
)
from homodgcat.schemas.helpers import snapshot_has_dialogue_sources
from homodgcat.schemas.loader import load_mapping_for_version, mapping_version_label
from homodgcat.schemas.models import (
    DIALOGUE_SOURCES,
    CoreSchemaBootData,
    FieldMapping,
)
from homodgcat.schemas.resolver import (
    active_schema_snapshots,
    resolve_active_schemas,
    resolve_core_active_schemas_with_boot,
)
from homodgcat.sources.timeline import (
    Snapshot,
    SnapshotReaderSpec,
    SnapshotTimeline,
    git_sessions,
    load_timeline,
    open_reader_from_spec,
    reader_to_spec,
)
from homodgcat.text.models import TextPipelineResult
from homodgcat.text.pipeline import run_text_pipeline

type ChannelDocIds = Mapping[Channel, Mapping[Locale, Mapping[str, int]]]
type DialogueInput = Mapping[Channel, DialogueBuildResult] | DialogueBuildResult | None
type DialogueBuilderHook = Callable[
    [ChannelDocIds, ChannelDocIds],
    dict[Channel, DialogueBuildResult],
]
type StageCallback = Callable[[int, int, str], None]
type StatsCallback = Callable[[list[bm.VersionRow], bm.BundleCounts], None]

DEFAULT_ASYNC_DIALOGUE_MIN_DOCS = 10_000
_DEFAULT_TANTIVY_HEAP_SIZE = 512_000_000
_DEFAULT_TANTIVY_NUM_THREADS = 0
_HIGH_MEMORY_BYTES: Final = 16 * 1024 * 1024 * 1024
_OVERLAP_TANTIVY_MIN_DOCS: Final = 1_000


class _PreassembledChannelPayload(msgspec.Struct, kw_only=True, frozen=True):
    prebuilt_result: DialogueBuildResult
    missing_keys: tuple[str, ...]
    previous_baseline: DialogueBaselineSnapshot | None = None


class _PreassembledDialoguePayload(msgspec.Struct, kw_only=True, frozen=True):
    channels: dict[Channel, _PreassembledChannelPayload]


@dataclass(frozen=True, slots=True)
class _ActiveSchemaSpec:
    version: Version
    seq_idx: int
    version_label: str
    reader_spec: SnapshotReaderSpec


class _BgSchemaDialogueResult(msgspec.Struct, kw_only=True, frozen=True):
    active_channels: tuple[Channel, ...]
    filtered_specs: MultiChannelDialogueSpecs
    stage_path: str | None = None


def _noop_warmup() -> None:
    return None


def _make_staging_dir(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target, "build")
    staging.mkdir(parents=True, exist_ok=False)
    return staging


def _emit(on_stage: StageCallback | None, step: int, total: int, label: str) -> None:
    if on_stage is not None:
        on_stage(step, total, label)


def _dump_preassembled_stages(
    stages: Mapping[Channel, DialogueExtractionState],
    out_path: str,
) -> str:
    channels: dict[Channel, _PreassembledChannelPayload] = {}
    for channel, state in stages.items():
        if state.prebuilt_result is None:
            raise RuntimeError(
                f"Preassembled dialogue extraction returned no prebuilt_result for {channel}"
            )
        channels[channel] = _PreassembledChannelPayload(
            prebuilt_result=state.prebuilt_result,
            missing_keys=state.preassembled_missing_keys,
            previous_baseline=state.previous_baseline,
        )
    return dump_msgpack(out_path, _PreassembledDialoguePayload(channels=channels))


def _extract_dialogue_stage_worker(
    specs: MultiChannelDialogueSpecs,
    schemas_dir: str,
    substitutions: cm.SubstitutionTable,
    out_path: str,
    max_workers: int,
) -> str:
    stages = dp.extract_all_dialogue_stages_from_specs(
        specs,
        schemas=Path(schemas_dir),
        substitutions=substitutions,
        preassemble=True,
        max_workers=max_workers,
    )
    return _dump_preassembled_stages(stages, out_path)


def _resolve_schemas_and_extract_dialogue_worker(
    schema_specs: tuple[_ActiveSchemaSpec, ...],
    rel_latest_label: str,
    rel_previous_label: str | None,
    beta_latest_label: str | None,
    core_boot: dict[str, CoreSchemaBootData],
    schemas_dir: str,
    schema_workers: int,
    extract_dialogue: bool,
    substitutions: cm.SubstitutionTable,
    out_path: str | None,
    dialogue_workers: int,
) -> _BgSchemaDialogueResult:
    schemas_root = Path(schemas_dir)
    spec_by_label = {item.version_label: item for item in schema_specs}
    schema_pool_workers = (
        min(len(schema_specs) - 1, schema_workers - 1)
        if len(schema_specs) >= 2 and schema_workers > 1
        else 0
    )
    dlg_pool_workers = dialogue_workers if extract_dialogue and dialogue_workers > 1 else 0
    shared_pool_size = max(schema_pool_workers, dlg_pool_workers)
    shared_pool = spawn_executor(shared_pool_size) if shared_pool_size > 0 else None
    failed = False
    try:
        with git_sessions() as sessions:
            rel_snapshots: list[Snapshot] = []
            beta_snapshots: list[Snapshot] = []
            ordered_snaps: list[Snapshot] = []
            for item in schema_specs:
                reader = open_reader_from_spec(item.reader_spec, sessions)
                snap = Snapshot(
                    item.version,
                    item.seq_idx,
                    reader,
                    reader,
                    False,
                    item.version,
                )
                ordered_snaps.append(snap)
                if item.version.channel == "BETA":
                    beta_snapshots.append(snap)
                else:
                    rel_snapshots.append(snap)
            bg_timeline = SnapshotTimeline(
                rel_snapshots=tuple(rel_snapshots),
                beta_snapshots=tuple(beta_snapshots),
                sessions=(),
            )
            resolved = resolve_active_schemas(
                bg_timeline,
                out_dir=schemas_root,
                max_workers=schema_workers,
                snapshots=tuple(ordered_snaps),
                core_boot=core_boot,
                executor=shared_pool if schema_pool_workers > 0 else None,
            )

        resolved_mappings = {label: pair[0] for label, pair in resolved.items()}

        def _mapping_has_dialogue(label: str | None) -> bool:
            if label is None or (mapping := resolved_mappings.get(label)) is None:
                return False
            return any(src in mapping.sources for src in DIALOGUE_SOURCES)

        def _to_dialogue_spec(label: str) -> DialogueSnapshotSpec:
            item = spec_by_label[label]
            return DialogueSnapshotSpec(
                version_label=item.version.label,
                reader_kind=item.reader_spec.kind,
                path=item.reader_spec.path,
                commit_sha=item.reader_spec.commit_sha,
            )

        rel_has_dlg = _mapping_has_dialogue(rel_latest_label)
        beta_has_dlg = _mapping_has_dialogue(beta_latest_label)
        rel_latest_spec = _to_dialogue_spec(rel_latest_label) if rel_has_dlg else None
        rel_previous_spec = (
            _to_dialogue_spec(rel_previous_label)
            if rel_has_dlg
            and rel_previous_label is not None
            and _mapping_has_dialogue(rel_previous_label)
            else None
        )
        beta_latest_spec = (
            _to_dialogue_spec(beta_latest_label)
            if beta_has_dlg and beta_latest_label is not None
            else None
        )
        filtered_specs = MultiChannelDialogueSpecs(
            rel_latest=rel_latest_spec,
            rel_previous=rel_previous_spec,
            beta_latest=beta_latest_spec,
        )
        active_channels = tuple(
            ch for ch, enabled in (("REL", rel_has_dlg), ("BETA", beta_has_dlg)) if enabled
        )

        stage_path: str | None = None
        if extract_dialogue and active_channels and out_path is not None:
            stages = dp.extract_all_dialogue_stages_from_specs(
                filtered_specs,
                schemas=resolved_mappings,
                substitutions=substitutions,
                preassemble=True,
                max_workers=dialogue_workers,
                executor=shared_pool if dlg_pool_workers > 0 else None,
                preloaded_boot=core_boot,
            )
            stage_path = _dump_preassembled_stages(stages, out_path)
        return _BgSchemaDialogueResult(
            active_channels=active_channels,
            filtered_specs=filtered_specs,
            stage_path=stage_path,
        )
    except BaseException:
        failed = True
        raise
    finally:
        if shared_pool is not None:
            shared_pool.shutdown(wait=True, cancel_futures=failed)


def _build_active_schema_specs(
    snapshots: Sequence[Snapshot],
) -> tuple[_ActiveSchemaSpec, ...] | None:
    specs: list[_ActiveSchemaSpec] = []
    for snap in snapshots:
        reader_spec = reader_to_spec(snap.primary_reader)
        if reader_spec is None:
            return None
        specs.append(
            _ActiveSchemaSpec(
                version=snap.version,
                seq_idx=snap.seq_idx,
                version_label=mapping_version_label(snap.version),
                reader_spec=reader_spec,
            )
        )
    return tuple(specs)


def _patch_preassembled_payload(
    stage_path: str,
    active_channels: Sequence[Channel],
    doc_ids_by_channel: ChannelDocIds,
    sub_doc_ids_by_channel: ChannelDocIds,
    previous_rel_tm_doc_ids: Mapping[Locale, Mapping[str, int]] | None,
) -> dict[Channel, DialogueBuildResult] | None:
    payload = load_msgpack(stage_path, _PreassembledDialoguePayload, unlink=True)
    patched_by_channel: dict[Channel, DialogueBuildResult] = {}
    has_rel = "REL" in active_channels
    for ch in active_channels:
        ch_payload = payload.channels.get(ch)
        if ch_payload is None:
            return None
        tm_ids = doc_ids_by_channel[ch]
        sub_ids = sub_doc_ids_by_channel[ch]
        baseline_tm = (
            previous_rel_tm_doc_ids
            if ch == "REL"
            else (doc_ids_by_channel.get("REL") if has_rel else None)
        )
        patched = patch_preassembled_dialogue_result(
            ch_payload.prebuilt_result,
            missing_keys=ch_payload.missing_keys,
            doc_id_by_key_chs=tm_ids["CHS"],
            doc_id_by_key_en=tm_ids["EN"],
            subtitle_doc_id_by_key_chs=sub_ids["CHS"],
            subtitle_doc_id_by_key_en=sub_ids["EN"],
            previous_baseline=ch_payload.previous_baseline,
            baseline_doc_id_by_key_chs=(baseline_tm["CHS"] if baseline_tm is not None else None),
            baseline_doc_id_by_key_en=(baseline_tm["EN"] if baseline_tm is not None else None),
            in_place=True,
        )
        if patched is None:
            return None
        patched_by_channel[ch] = patched
    return patched_by_channel


def _format_version_opt(code: int | None) -> str | None:
    return format_version(code) if code is not None else None


def _effective_channel(
    version_codes: Mapping[TextSource, int | None],
    *,
    dialogue_version: str | None = None,
) -> bm.EffectiveLatestChannel:
    return bm.EffectiveLatestChannel(
        textmap=_format_version_opt(version_codes.get("TextMap")),
        readable=_format_version_opt(version_codes.get("Readable")),
        subtitle=_format_version_opt(version_codes.get("Subtitle")),
        dialogue=dialogue_version,
    )


def _has_dialogue_content(dialogue: DialogueBuildResult) -> bool:
    return bool(
        dialogue.collections
        or dialogue.chapters
        or dialogue.quests
        or dialogue.quest_subtitles
        or dialogue.conversations
        or dialogue.dialogue_lines
        or dialogue.speakers
        or dialogue.activities
    )


def _normalize_dialogue_input(dialogue: DialogueInput) -> dict[Channel, DialogueBuildResult]:
    if dialogue is None:
        return {}
    if isinstance(dialogue, DialogueBuildResult):
        return {"REL": dialogue}
    return {ch: dialogue[ch] for ch in CHANNELS if ch in dialogue}


def _extract_result_doc_ids(
    result: TextPipelineResult,
    channels: Sequence[Channel],
) -> tuple[
    dict[Channel, dict[Locale, dict[str, int]]],
    dict[Channel, dict[Locale, dict[str, int]]],
]:
    tm_by_channel: dict[Channel, dict[Locale, dict[str, int]]] = {}
    sub_by_channel: dict[Channel, dict[Locale, dict[str, int]]] = {}
    scan_rel = False
    scan_beta = False
    for ch in channels:
        if ch == "REL" and result.latest_rel_textmap_doc_ids is not None:
            tm_by_channel["REL"] = result.latest_rel_textmap_doc_ids
            sub_by_channel["REL"] = result.latest_rel_subtitle_doc_ids or {"CHS": {}, "EN": {}}
        elif ch == "BETA" and result.latest_beta_textmap_doc_ids is not None:
            tm_by_channel["BETA"] = result.latest_beta_textmap_doc_ids
            sub_by_channel["BETA"] = result.latest_beta_subtitle_doc_ids or {"CHS": {}, "EN": {}}
        else:
            tm_by_channel[ch] = {"CHS": {}, "EN": {}}
            sub_by_channel[ch] = {"CHS": {}, "EN": {}}
            if ch == "REL":
                scan_rel = True
            else:
                scan_beta = True
    if scan_rel or scan_beta:
        for record in result.text_records:
            src = record.text_source
            if src not in ("TextMap", "Subtitle"):
                continue
            target = tm_by_channel if src == "TextMap" else sub_by_channel
            if scan_rel and record.in_latest_rel:
                target["REL"][record.locale][record.text_key] = record.doc_id
            if scan_beta and record.in_latest_beta:
                target["BETA"][record.locale][record.text_key] = record.doc_id
    return tm_by_channel, sub_by_channel


def _has_dialogue_schema(schemas_root: Path, version: Version) -> bool:
    try:
        mapping = load_mapping_for_version(schemas_root, version)
    except FileNotFoundError:
        return False
    return any(src in mapping.sources for src in DIALOGUE_SOURCES)


def _resolve_filtered_dialogue_specs(
    timeline: SnapshotTimeline, schemas_root: Path
) -> tuple[MultiChannelDialogueSpecs, tuple[Channel, ...]]:
    raw_specs = dp.resolve_dialogue_channel_specs(timeline)
    rel_has_dlg = snapshot_has_dialogue_sources(timeline.latest_rel) and _has_dialogue_schema(
        schemas_root, timeline.latest_rel.version
    )
    beta_has_dlg = (
        timeline.latest_beta is not None
        and snapshot_has_dialogue_sources(timeline.latest_beta)
        and _has_dialogue_schema(schemas_root, timeline.latest_beta.version)
    )
    rel_latest = raw_specs.rel_latest if rel_has_dlg else None
    rel_previous = (
        raw_specs.rel_previous
        if rel_has_dlg
        and raw_specs.rel_previous is not None
        and _has_dialogue_schema(schemas_root, parse_version(raw_specs.rel_previous.version_label))
        else None
    )
    beta_latest = raw_specs.beta_latest if beta_has_dlg else None
    active_channels = tuple(
        ch for ch, enabled in (("REL", rel_has_dlg), ("BETA", beta_has_dlg)) if enabled
    )
    return (
        MultiChannelDialogueSpecs(
            rel_latest=rel_latest,
            rel_previous=rel_previous,
            beta_latest=beta_latest,
        ),
        active_channels,
    )


def _copy_embedded_schemas(schemas_source: Path | None, staging_dir: Path) -> None:
    if schemas_source is None or not schemas_source.is_dir():
        return
    json_files = sorted(
        path
        for path in schemas_source.glob("*.json")
        if path.is_file() and not path.is_symlink() and not mf.is_ignored_bundle_file(path)
    )
    if not json_files:
        return
    target_dir = staging_dir / bm.SCHEMAS_DIRNAME
    target_dir.mkdir(parents=True, exist_ok=True)
    for src_path in json_files:
        shutil.copyfile(src_path, target_dir / src_path.name)


def _build_bundle_from_pipeline_result(
    result: TextPipelineResult,
    out_dir: str | Path,
    *,
    dialogue: DialogueInput = None,
    dialogue_builder: DialogueBuilderHook | None = None,
    dialogue_channels: Sequence[Channel] = (),
    pack_path: str | Path | None = None,
    heap_size: int = _DEFAULT_TANTIVY_HEAP_SIZE,
    num_threads: int = _DEFAULT_TANTIVY_NUM_THREADS,
    workers: int | None = None,
    concurrency: BuildConcurrency | None = None,
    defer_dialogue: bool | None = None,
    built_at_utc: str | None = None,
    on_stage: StageCallback | None = None,
    on_stats: StatsCallback | None = None,
    stage_offset: int = 0,
    stage_total: int | None = None,
    schemas_embed_dir: Path | None = None,
    schemas_swap: tuple[Path, Path] | None = None,
) -> bm.Manifest:
    resolved = concurrency if concurrency is not None else resolve_build_concurrency(workers)
    should_defer = (not resolved.dialogue_overlap) if defer_dialogue is None else defer_dialogue
    mem_bytes = detect_memory_bytes()
    run_gc = mem_bytes is None or mem_bytes < _HIGH_MEMORY_BYTES
    total = stage_total or (stage_offset + (4 if pack_path is not None else 3))
    bundle_dir = Path(out_dir).resolve()
    staging_dir = _make_staging_dir(bundle_dir)
    sqlite_path = staging_dir / bm.SQLITE_FILENAME
    staged_archive: Path | None = None
    version_labels = (
        _format_version_opt(result.latest_rel_code),
        _format_version_opt(result.previous_rel_code),
        _format_version_opt(result.latest_beta_code),
        _format_version_opt(result.previous_beta_base_code),
    )
    effective_latest_rel = dict(result.effective_latest_rel)
    effective_latest_beta = dict(result.effective_latest_beta)
    has_beta_version = result.latest_beta_code is not None
    dialogue_by_channel = _normalize_dialogue_input(dialogue)
    target_channels: tuple[Channel, ...] = (
        tuple(dialogue_channels)
        if dialogue_channels
        else tuple(ch for ch in CHANNELS if ch == "REL" or has_beta_version)
    )

    try:
        has_dialogue = bool(dialogue_by_channel) or dialogue_builder is not None
        _emit(
            on_stage,
            stage_offset + 1,
            total,
            "Writing SQLite and dialogue" if has_dialogue else "Writing SQLite",
        )
        high_mem = mem_bytes is not None and mem_bytes >= _HIGH_MEMORY_BYTES
        can_overlap_tantivy = (
            (not should_defer)
            and high_mem
            and resolved.workers >= 4
            and resolved.tantivy_workers > 1
            and len(result.distinct_texts) >= _OVERLAP_TANTIVY_MIN_DOCS
        )
        with contextlib.ExitStack() as build_stack:
            tantivy_session: OverlappedTantivySession | None = (
                build_stack.enter_context(
                    start_overlapped_tantivy(
                        staging_dir,
                        result.distinct_texts,
                        heap_size=heap_size,
                        num_threads=num_threads,
                        concurrency=resolved,
                    )
                )
                if can_overlap_tantivy
                else None
            )
            if not should_defer and not dialogue_by_channel and dialogue_builder is not None:
                tm_doc_ids, sub_doc_ids = _extract_result_doc_ids(result, target_channels)
                dialogue_by_channel = dialogue_builder(tm_doc_ids, sub_doc_ids)
                dialogue_builder = None
            deferred = dialogue_builder if not dialogue_by_channel else None
            single_pass = deferred is None

            prepared_text: sw.PreparedTextWriteData | None = None
            prepared_dialogue: sw.PreparedDialogueWriteData | None = None
            if tantivy_session is not None:
                prepared_dialogue = sw.prepare_dialogue_write_data(dialogue_by_channel)
                tantivy_session.start_alpha_merge()
                prepared_text = sw.prepare_text_write_data(
                    text_records=result.text_records,
                    excel_files=result.excel_files,
                    excel_refs=result.excel_refs,
                    excel_file_contents=result.excel_file_contents,
                    excel_diffs=result.excel_diffs,
                    dialogue_result=dialogue_by_channel,
                    populate_ref_kinds=True,
                    prepared_dialogue=prepared_dialogue,
                    rec_shard_targets=tantivy_session.rec_shard_targets,
                )
                shared_meta_path, dlg_buckets = (
                    index_stream.prepare_in_memory_stream_data_with_buckets(
                        tantivy_session.tmp_dir,
                        changelog_entries=result.changelog_entries,
                        prepared_text=prepared_text,
                        prepared_dialogue=prepared_dialogue,
                        shard_ranges_by_locale=tantivy_session.shard_ranges_by_locale,
                    )
                )
                tantivy_session.dispatch_tokenizers(shared_meta_path, dlg_buckets)

            conn, tmp_path = sw.open_sqlite_staging(sqlite_path)
            dialogue_pruned = False
            try:
                sw.write_text_tables(
                    conn,
                    versions=result.versions,
                    distinct_texts=result.distinct_texts,
                    text_records=result.text_records,
                    readable_titles=result.readable_titles,
                    excel_files=result.excel_files,
                    excel_refs=result.excel_refs,
                    excel_file_contents=result.excel_file_contents,
                    excel_diffs=result.excel_diffs,
                    changelog_entries=result.changelog_entries,
                    dialogue_result=dialogue_by_channel if single_pass else None,
                    populate_ref_kinds=True if single_pass else None,
                    prepared=prepared_text,
                )
                del result
                prepared_text = None
                if run_gc:
                    gc.collect()
                if deferred is not None:
                    conn.execute("PRAGMA shrink_memory")
                    tm_doc_ids = {
                        ch: dp.read_channel_doc_ids(conn, ch, bm.TEXT_SOURCE_TEXTMAP)
                        for ch in target_channels
                    }
                    sub_doc_ids = {
                        ch: dp.read_channel_doc_ids(conn, ch, bm.TEXT_SOURCE_SUBTITLE)
                        for ch in target_channels
                    }
                    dialogue_by_channel = deferred(tm_doc_ids, sub_doc_ids)
                rel_dialogue_ver = (
                    version_labels[0]
                    if (rel_dlg := dialogue_by_channel.get("REL")) is not None
                    and _has_dialogue_content(rel_dlg)
                    else None
                )
                beta_dialogue_ver = (
                    version_labels[2]
                    if (beta_dlg := dialogue_by_channel.get("BETA")) is not None
                    and _has_dialogue_content(beta_dlg)
                    else None
                )
                effective_latest = bm.EffectiveLatest(
                    rel=_effective_channel(effective_latest_rel, dialogue_version=rel_dialogue_ver),
                    beta=(
                        _effective_channel(
                            effective_latest_beta, dialogue_version=beta_dialogue_ver
                        )
                        if has_beta_version
                        else None
                    ),
                )
                if dialogue_by_channel:
                    sw.write_dialogue_tables(conn, dialogue_by_channel, prepared=prepared_dialogue)
                    del dialogue_by_channel
                    prepared_dialogue = None
                    if run_gc:
                        gc.collect()
                    if not single_pass:
                        sw.prune_dialogue_excel_overlap(conn)
                        dialogue_pruned = True
                else:
                    prepared_dialogue = None
            except BaseException:
                conn.close()
                tmp_path.unlink(missing_ok=True)
                raise

            sw.finalize_sqlite(
                conn,
                tmp_path,
                sqlite_path,
                prune_overlap=not single_pass and not dialogue_pruned,
                ref_kinds_populated=single_pass,
                threads=resolved.sqlite_threads,
            )

            resolved_stats: tuple[list[bm.VersionRow], bm.BundleCounts] | None = None
            archive_target = Path(pack_path) if pack_path is not None else None
            if resolved.workers <= 1:
                _emit(on_stage, stage_offset + 2, total, "Building Tantivy indexes")
                build_tantivy_indexes(
                    staging_dir,
                    sqlite_path,
                    heap_size=heap_size,
                    num_threads=num_threads,
                    max_workers=resolved.tantivy_workers,
                )
                _emit(on_stage, stage_offset + 3, total, "Writing manifest and checksums")
                _copy_embedded_schemas(schemas_embed_dir, staging_dir)
                manifest = mf.build_manifest(
                    bundle_dir=staging_dir,
                    latest_rel=version_labels[0],
                    previous_rel=version_labels[1],
                    latest_beta=version_labels[2],
                    previous_beta_base=version_labels[3],
                    effective_latest=effective_latest,
                    built_at_utc=built_at_utc,
                    max_workers=resolved.manifest_workers,
                )
                mf.write_manifest(staging_dir, manifest)
                if archive_target is not None:
                    _emit(on_stage, stage_offset + 4, total, "Packing .tar.zst archive")
                    staged_archive = stage_bundle_archive(
                        staging_dir, archive_target, nb_workers=resolved.archive_workers
                    )
                if on_stats is not None:
                    resolved_stats = mf.read_sqlite_stats(sqlite_path)
            else:
                bg_pool = ThreadPoolExecutor(max_workers=2 if on_stats is not None else 1)
                bg_failed = False
                try:
                    sha_future = bg_pool.submit(mf.compute_file_sha256, sqlite_path)
                    stats_future = (
                        bg_pool.submit(mf.read_sqlite_stats, sqlite_path) if on_stats else None
                    )
                    _emit(on_stage, stage_offset + 2, total, "Building Tantivy indexes")
                    if tantivy_session is not None:
                        tantivy_session.finish()
                        tantivy_session.close()
                    else:
                        build_tantivy_indexes(
                            staging_dir,
                            sqlite_path,
                            heap_size=heap_size,
                            num_threads=num_threads,
                            max_workers=resolved.tantivy_workers,
                        )
                    _emit(on_stage, stage_offset + 3, total, "Writing manifest and checksums")
                    _copy_embedded_schemas(schemas_embed_dir, staging_dir)
                    manifest = mf.build_manifest(
                        bundle_dir=staging_dir,
                        latest_rel=version_labels[0],
                        previous_rel=version_labels[1],
                        latest_beta=version_labels[2],
                        previous_beta_base=version_labels[3],
                        effective_latest=effective_latest,
                        built_at_utc=built_at_utc,
                        precomputed_sha256={bm.SQLITE_FILENAME: sha_future.result()},
                        max_workers=resolved.manifest_workers,
                    )
                    mf.write_manifest(staging_dir, manifest)
                    if archive_target is not None:
                        _emit(on_stage, stage_offset + 4, total, "Packing .tar.zst archive")
                        staged_archive = stage_bundle_archive(
                            staging_dir, archive_target, nb_workers=resolved.archive_workers
                        )
                    if stats_future is not None:
                        resolved_stats = stats_future.result()
                except BaseException:
                    bg_failed = True
                    raise
                finally:
                    bg_pool.shutdown(wait=True, cancel_futures=bg_failed)

        replace_dir(staging_dir, bundle_dir)
        if staged_archive is not None and archive_target is not None:
            staged_archive.replace(archive_target)
            staged_archive = None
        if schemas_swap is not None:
            replace_dir(*schemas_swap)
    except BaseException:
        if staged_archive is not None:
            staged_archive.unlink(missing_ok=True)
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    if on_stats is not None and resolved_stats is not None:
        on_stats(*resolved_stats)
    return manifest


def build_bundle_from_pipeline_result(
    result: TextPipelineResult,
    out_dir: str | Path,
    *,
    dialogue: DialogueInput = None,
    dialogue_builder: DialogueBuilderHook | None = None,
    pack_path: str | Path | None = None,
    heap_size: int = _DEFAULT_TANTIVY_HEAP_SIZE,
    num_threads: int = _DEFAULT_TANTIVY_NUM_THREADS,
    workers: int | None = None,
    built_at_utc: str | None = None,
    on_stage: StageCallback | None = None,
    on_stats: StatsCallback | None = None,
) -> bm.Manifest:
    return _build_bundle_from_pipeline_result(
        result,
        out_dir,
        dialogue=dialogue,
        dialogue_builder=dialogue_builder,
        pack_path=pack_path,
        heap_size=heap_size,
        num_threads=num_threads,
        workers=workers,
        built_at_utc=built_at_utc,
        on_stage=on_stage,
        on_stats=on_stats,
    )


def build_bundle(
    *,
    out_dir: str | Path,
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
    substitutions_path: str | Path = cm.DEFAULT_SUBSTITUTIONS_PATH,
    schemas_dir: str | Path | None = None,
    schemas_out_dir: str | Path | None = None,
    pack_path: str | Path | None = None,
    heap_size: int = _DEFAULT_TANTIVY_HEAP_SIZE,
    num_threads: int = _DEFAULT_TANTIVY_NUM_THREADS,
    workers: int | None = None,
    async_dialogue_min_docs: int = DEFAULT_ASYNC_DIALOGUE_MIN_DOCS,
    on_stage: StageCallback | None = None,
    on_stats: StatsCallback | None = None,
) -> bm.Manifest:
    if schemas_dir is not None and schemas_out_dir is not None:
        raise ValueError("schemas_dir and schemas_out_dir cannot both be specified")
    if schemas_out_dir is not None:
        resolved_schemas_out = Path(schemas_out_dir).resolve()
        resolved_out = Path(out_dir).resolve()
        if resolved_schemas_out == resolved_out or resolved_schemas_out.is_relative_to(
            resolved_out
        ):
            raise ValueError(
                f"schemas_out_dir cannot be inside or equal to out_dir: {resolved_schemas_out}"
            )
    if async_dialogue_min_docs < 0:
        raise ValueError("async_dialogue_min_docs must be non-negative")
    concurrency = resolve_build_concurrency(workers)

    total = 7 if pack_path is not None else 6
    substitutions = load_substitutions(substitutions_path)
    schemas_staging: Path | None = None
    schemas_swap: tuple[Path, Path] | None = None
    dialogue_pool: ProcessPoolExecutor | None = None
    text_pool: ProcessPoolExecutor | None = None
    dialogue_future: Future[str] | None = None
    bg_schema_dialogue_future: Future[_BgSchemaDialogueResult] | None = None

    with contextlib.ExitStack() as stack:
        try:
            _emit(on_stage, 1, total, "Loading timeline")
            timeline = stack.enter_context(load_timeline(sources_path, registry_path=registry_path))

            active_specs: tuple[_ActiveSchemaSpec, ...] | None = None
            if schemas_dir is None:
                if schemas_out_dir is not None:
                    target = Path(schemas_out_dir).resolve()
                    schemas_staging = schemas_root = _make_staging_dir(target)
                    schemas_swap = (schemas_staging, target)
                else:
                    schemas_root = Path(
                        stack.enter_context(
                            tempfile.TemporaryDirectory(
                                prefix="homodgcat_schemas_", ignore_cleanup_errors=True
                            )
                        )
                    )
                if concurrency.dialogue_overlap:
                    active_specs = _build_active_schema_specs(active_schema_snapshots(timeline))
            else:
                schemas_root = Path(schemas_dir)

            split_schemas = (
                schemas_dir is None and concurrency.dialogue_overlap and active_specs is not None
            )
            previous_rel_tm_doc_ids: dict[Locale, dict[str, int]] | None = None

            if split_schemas:
                assert active_specs is not None
                _emit(on_stage, 2, total, "Resolving active schemas")
                core_snaps: tuple[Snapshot, ...] = (
                    (timeline.latest_rel, timeline.latest_beta)
                    if timeline.latest_beta is not None
                    else (timeline.latest_rel,)
                )
                text_pool_workers = (
                    1
                    if len(timeline.snapshots) <= 1
                    else max(1, min(concurrency.text_workers, len(timeline.snapshots)))
                )
                warmup_futures: list[Future[None]] = []
                if text_pool_workers > 1:
                    text_pool = spawn_executor(text_pool_workers)
                    warmup_count = max(0, text_pool_workers - max(0, len(core_snaps) - 1))
                    warmup_futures = [text_pool.submit(_noop_warmup) for _ in range(warmup_count)]
                core_boot_by_label = resolve_core_active_schemas_with_boot(
                    timeline,
                    out_dir=None,
                    snapshots=core_snaps,
                    max_workers=concurrency.schema_workers,
                    executor=text_pool,
                )
                for warmup_fut in warmup_futures:
                    warmup_fut.result()
                text_schemas: dict[str, FieldMapping] = {
                    label: boot.mapping for label, boot in core_boot_by_label.items()
                }
                preloaded_boot: dict[Channel, CoreSchemaBootData] = {
                    "REL": core_boot_by_label[mapping_version_label(timeline.latest_rel.version)]
                }
                if timeline.latest_beta is not None:
                    preloaded_boot["BETA"] = core_boot_by_label[
                        mapping_version_label(timeline.latest_beta.version)
                    ]

                want_dialogue_overlap = async_dialogue_min_docs <= 1 or (
                    async_dialogue_min_docs <= 1_000_000
                    and (
                        len(timeline.snapshots) >= 6
                        or len(timeline.latest_rel.list_files("ExcelBinOutput")) >= 100
                    )
                )
                stage_out_path: str | None = None
                if want_dialogue_overlap:
                    stage_tmp = stack.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix="homodgcat_dlg_stage_", ignore_cleanup_errors=True
                        )
                    )
                    stage_out_path = str(Path(stage_tmp) / "dialogue_stage.msgpack")

                _emit(on_stage, 3, total, "Running text pipeline")
                pool = dialogue_pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=configure_worker_logging,
                    initargs=(current_log_level(),),
                    max_tasks_per_child=1,
                )
                bg_schema_dialogue_future = pool.submit(
                    _resolve_schemas_and_extract_dialogue_worker,
                    active_specs,
                    mapping_version_label(timeline.latest_rel.version),
                    (
                        mapping_version_label(timeline.previous_rel.version)
                        if timeline.previous_rel is not None
                        else None
                    ),
                    (
                        mapping_version_label(timeline.latest_beta.version)
                        if timeline.latest_beta is not None
                        else None
                    ),
                    core_boot_by_label,
                    str(schemas_root.resolve()),
                    concurrency.schema_workers,
                    want_dialogue_overlap,
                    substitutions,
                    stage_out_path,
                    concurrency.dialogue_workers,
                )
                del core_boot_by_label

                def _build_dialogue_from_bg(
                    doc_ids_by_channel: ChannelDocIds,
                    sub_doc_ids_by_channel: ChannelDocIds,
                ) -> dict[Channel, DialogueBuildResult]:
                    nonlocal bg_schema_dialogue_future, dialogue_pool, previous_rel_tm_doc_ids
                    try:
                        assert bg_schema_dialogue_future is not None
                        future, bg_pool = bg_schema_dialogue_future, dialogue_pool
                        bg_schema_dialogue_future = dialogue_pool = None
                        try:
                            bg_result = future.result()
                        finally:
                            if bg_pool is not None:
                                bg_pool.shutdown(wait=True)
                        if not bg_result.active_channels:
                            return {}
                        if bg_result.stage_path is not None:
                            patched = _patch_preassembled_payload(
                                bg_result.stage_path,
                                bg_result.active_channels,
                                doc_ids_by_channel,
                                sub_doc_ids_by_channel,
                                previous_rel_tm_doc_ids,
                            )
                            if patched is not None:
                                return patched
                        stages = dp.extract_all_dialogue_stages_from_specs(
                            bg_result.filtered_specs,
                            schemas=schemas_root,
                            substitutions=substitutions,
                            max_workers=concurrency.dialogue_workers,
                        )
                        has_rel = "REL" in bg_result.active_channels
                        return {
                            ch: dp.assemble_dialogue_stage(
                                state,
                                substitutions=substitutions,
                                textmap_doc_ids=doc_ids_by_channel[ch],
                                subtitle_doc_ids=sub_doc_ids_by_channel[ch],
                                baseline_textmap_doc_ids=(
                                    previous_rel_tm_doc_ids
                                    if ch == "REL"
                                    else (doc_ids_by_channel.get("REL") if has_rel else None)
                                ),
                            )
                            for ch, state in stages.items()
                        }
                    finally:
                        previous_rel_tm_doc_ids = None
                        timeline.close()

                def _run_text_split() -> TextPipelineResult:
                    nonlocal previous_rel_tm_doc_ids, text_pool
                    try:
                        result = run_text_pipeline(
                            timeline,
                            substitutions=substitutions,
                            schemas=text_schemas,
                            max_workers=concurrency.text_workers,
                            preloaded_boot=preloaded_boot,
                            executor=text_pool,
                        )
                    finally:
                        if text_pool is not None:
                            text_pool.shutdown(wait=True, cancel_futures=True)
                            text_pool = None
                    previous_rel_tm_doc_ids = result.previous_rel_textmap_doc_ids
                    return result

                text_result = _run_text_split()
                preloaded_boot.clear()
                manifest = _build_bundle_from_pipeline_result(
                    text_result,
                    out_dir,
                    dialogue_builder=_build_dialogue_from_bg,
                    dialogue_channels=(),
                    pack_path=pack_path,
                    heap_size=heap_size,
                    num_threads=num_threads,
                    concurrency=concurrency,
                    defer_dialogue=False,
                    on_stage=on_stage,
                    on_stats=on_stats,
                    stage_offset=3,
                    stage_total=total,
                    schemas_embed_dir=schemas_root,
                    schemas_swap=schemas_swap,
                )
                schemas_staging = None
                return manifest

            if schemas_dir is None:
                _emit(on_stage, 2, total, "Resolving active schemas")
                resolve_active_schemas(
                    timeline, out_dir=schemas_root, max_workers=concurrency.schema_workers
                )
            else:
                _emit(on_stage, 2, total, "Loading schemas")

            filtered_specs, active_dialogue_channels = _resolve_filtered_dialogue_specs(
                timeline, schemas_root
            )
            dialogue_builder: DialogueBuilderHook | None = None
            overlap_specs: MultiChannelDialogueSpecs | None = None
            if active_dialogue_channels:
                can_spec_extract = (
                    "REL" not in active_dialogue_channels or filtered_specs.rel_latest is not None
                ) and (
                    "BETA" not in active_dialogue_channels or filtered_specs.beta_latest is not None
                )
                allow_overlap = concurrency.dialogue_overlap or (
                    workers is None and async_dialogue_min_docs <= 1
                )
                want_overlap = allow_overlap and (
                    async_dialogue_min_docs <= 1
                    or (
                        async_dialogue_min_docs <= 1_000_000
                        and (
                            len(timeline.snapshots) >= 6
                            or len(timeline.latest_rel.list_files("ExcelBinOutput")) >= 100
                        )
                    )
                )
                if can_spec_extract and want_overlap:
                    overlap_specs = filtered_specs

                def _build_dialogue(
                    doc_ids_by_channel: ChannelDocIds,
                    sub_doc_ids_by_channel: ChannelDocIds,
                ) -> dict[Channel, DialogueBuildResult]:
                    nonlocal dialogue_future, dialogue_pool, previous_rel_tm_doc_ids
                    try:
                        if dialogue_future is not None:
                            future, bg_pool = dialogue_future, dialogue_pool
                            dialogue_future = dialogue_pool = None
                            try:
                                stage_path = future.result()
                            finally:
                                if bg_pool is not None:
                                    bg_pool.shutdown(wait=True)
                            patched = _patch_preassembled_payload(
                                stage_path,
                                active_dialogue_channels,
                                doc_ids_by_channel,
                                sub_doc_ids_by_channel,
                                previous_rel_tm_doc_ids,
                            )
                            if patched is not None:
                                return patched
                        if can_spec_extract:
                            stages = dp.extract_all_dialogue_stages_from_specs(
                                filtered_specs,
                                schemas=schemas_root,
                                substitutions=substitutions,
                                max_workers=concurrency.dialogue_workers,
                            )
                        else:
                            all_stages = dp.extract_all_dialogue_stages(
                                timeline,
                                schemas=schemas_root,
                                substitutions=substitutions,
                                max_workers=concurrency.dialogue_workers,
                            )
                            stages = {
                                ch: all_stages[ch]
                                for ch in active_dialogue_channels
                                if ch in all_stages
                            }
                        return {
                            ch: dp.assemble_dialogue_stage(
                                state,
                                substitutions=substitutions,
                                textmap_doc_ids=doc_ids_by_channel[ch],
                                subtitle_doc_ids=sub_doc_ids_by_channel[ch],
                                baseline_textmap_doc_ids=(
                                    previous_rel_tm_doc_ids
                                    if ch == "REL"
                                    else doc_ids_by_channel.get("REL")
                                ),
                            )
                            for ch, state in stages.items()
                        }
                    finally:
                        previous_rel_tm_doc_ids = None
                        timeline.close()

                dialogue_builder = _build_dialogue

            _emit(on_stage, 3, total, "Running text pipeline")
            if overlap_specs is not None:
                stage_tmp = stack.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="homodgcat_dlg_stage_", ignore_cleanup_errors=True
                    )
                )
                pool = dialogue_pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=configure_worker_logging,
                    initargs=(current_log_level(),),
                    max_tasks_per_child=1,
                )
                dialogue_future = pool.submit(
                    _extract_dialogue_stage_worker,
                    overlap_specs,
                    str(schemas_root.resolve()),
                    substitutions,
                    str(Path(stage_tmp) / "dialogue_stage.msgpack"),
                    concurrency.dialogue_workers,
                )

            def _run_text() -> TextPipelineResult:
                nonlocal previous_rel_tm_doc_ids
                result = run_text_pipeline(
                    timeline,
                    substitutions=substitutions,
                    schemas=schemas_root,
                    max_workers=concurrency.text_workers,
                )
                previous_rel_tm_doc_ids = result.previous_rel_textmap_doc_ids
                if dialogue_builder is None:
                    timeline.close()
                return result

            manifest = _build_bundle_from_pipeline_result(
                _run_text(),
                out_dir,
                dialogue_builder=dialogue_builder,
                dialogue_channels=active_dialogue_channels,
                pack_path=pack_path,
                heap_size=heap_size,
                num_threads=num_threads,
                concurrency=concurrency,
                defer_dialogue=overlap_specs is None and not concurrency.dialogue_overlap,
                on_stage=on_stage,
                on_stats=on_stats,
                stage_offset=3,
                stage_total=total,
                schemas_embed_dir=schemas_root,
                schemas_swap=schemas_swap,
            )
            schemas_staging = None
            return manifest
        except BaseException:
            if text_pool is not None:
                text_pool.shutdown(wait=True, cancel_futures=True)
                text_pool = None
            if dialogue_pool is not None:
                dialogue_pool.shutdown(wait=True, cancel_futures=True)
                dialogue_pool = None
            if schemas_staging is not None:
                shutil.rmtree(schemas_staging, ignore_errors=True)
            raise
        finally:
            if text_pool is not None:
                text_pool.shutdown(wait=True)
            if dialogue_pool is not None:
                dialogue_pool.shutdown(wait=True)
