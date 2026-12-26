from __future__ import annotations

import contextlib
import gc
import multiprocessing
import shutil
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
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
from homodgcat.schemas.models import DIALOGUE_SOURCES, CoreSchemaBootData, FieldMapping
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
    [ChannelDocIds, ChannelDocIds], dict[Channel, DialogueBuildResult]
]
type StageCallback = Callable[[int, int, str], None]
type StatsCallback = Callable[[list[bm.VersionRow], bm.BundleCounts], None]
type _ActiveSchemaSpec = tuple[Version, int, str, SnapshotReaderSpec]

DEFAULT_ASYNC_DIALOGUE_MIN_DOCS = 10_000
_DEFAULT_TANTIVY_HEAP_SIZE = 512_000_000
_DEFAULT_TANTIVY_NUM_THREADS = 0
_HIGH_MEMORY_BYTES: Final = 16 * 1024 * 1024 * 1024
_OVERLAP_TANTIVY_MIN_DOCS: Final = 1_000
_DLG_CONTENT_ATTRS: Final = (
    "collections",
    "chapters",
    "quests",
    "quest_subtitles",
    "conversations",
    "dialogue_lines",
    "speakers",
    "activities",
)


class _PreassembledChannelPayload(msgspec.Struct, kw_only=True, frozen=True):
    prebuilt_result: DialogueBuildResult
    missing_keys: tuple[str, ...]
    previous_baseline: DialogueBaselineSnapshot | None = None


class _PreassembledDialoguePayload(msgspec.Struct, kw_only=True, frozen=True):
    channels: dict[Channel, _PreassembledChannelPayload]


class _BgSchemaDialogueResult(msgspec.Struct, kw_only=True, frozen=True):
    active_channels: tuple[Channel, ...]
    filtered_specs: MultiChannelDialogueSpecs
    stage_path: str | None = None


@dataclass(frozen=True, slots=True)
class _BuildOpts:
    dialogue_channels: tuple[Channel, ...] = ()
    concurrency: BuildConcurrency | None = None
    defer_dialogue: bool | None = None
    stage_offset: int = 0
    stage_total: int | None = None
    schemas_embed_dir: Path | None = None
    schemas_swap: tuple[Path, Path] | None = None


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


def _spawn_single_bg_pool() -> ProcessPoolExecutor:
    return ProcessPoolExecutor(
        max_workers=1,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=configure_worker_logging,
        initargs=(current_log_level(),),
        max_tasks_per_child=1,
    )


@contextlib.contextmanager
def _managed_threads(max_workers: int) -> Generator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=max_workers)
    failed = False
    try:
        yield pool
    except BaseException:
        failed = True
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=failed)


def _should_overlap_dialogue(timeline: SnapshotTimeline, min_docs: int) -> bool:
    return min_docs <= 1 or (
        min_docs <= 1_000_000
        and (
            len(timeline.snapshots) >= 6
            or len(timeline.latest_rel.list_files("ExcelBinOutput")) >= 100
        )
    )


def _dump_preassembled_stages(
    stages: Mapping[Channel, DialogueExtractionState], out_path: str
) -> str:
    channels: dict[Channel, _PreassembledChannelPayload] = {}
    for ch, st in stages.items():
        if st.prebuilt_result is None:
            raise RuntimeError(
                f"Preassembled dialogue extraction returned no prebuilt_result for {ch}"
            )
        channels[ch] = _PreassembledChannelPayload(
            prebuilt_result=st.prebuilt_result,
            missing_keys=st.preassembled_missing_keys,
            previous_baseline=st.previous_baseline,
        )
    return dump_msgpack(out_path, _PreassembledDialoguePayload(channels=channels))


def _extract_dialogue_stage_worker(
    specs: MultiChannelDialogueSpecs,
    active_channels: tuple[Channel, ...],
    schemas_dir: str,
    substitutions: cm.SubstitutionTable,
    out_path: str,
    max_workers: int,
) -> _BgSchemaDialogueResult:
    stages = dp.extract_all_dialogue_stages_from_specs(
        specs,
        schemas=Path(schemas_dir),
        substitutions=substitutions,
        preassemble=True,
        max_workers=max_workers,
    )
    return _BgSchemaDialogueResult(
        active_channels=active_channels,
        filtered_specs=specs,
        stage_path=_dump_preassembled_stages(stages, out_path),
    )


def _filter_dialogue_specs(
    raw: MultiChannelDialogueSpecs,
    *,
    rel_ok: bool,
    rel_prev_ok: bool,
    beta_ok: bool,
) -> tuple[MultiChannelDialogueSpecs, tuple[Channel, ...]]:
    active = tuple(ch for ch, on in (("REL", rel_ok), ("BETA", beta_ok)) if on)
    return (
        MultiChannelDialogueSpecs(
            rel_latest=raw.rel_latest if rel_ok else None,
            rel_previous=raw.rel_previous if rel_ok and rel_prev_ok else None,
            beta_latest=raw.beta_latest if beta_ok else None,
        ),
        active,
    )


def _resolve_schemas_and_extract_dialogue_worker(
    schema_specs: tuple[_ActiveSchemaSpec, ...],
    labels: tuple[str, str | None, str | None],
    core_boot: dict[str, CoreSchemaBootData],
    schemas_dir: str,
    workers: tuple[int, int],
    extract_dialogue: bool,
    substitutions: cm.SubstitutionTable,
    out_path: str | None,
) -> _BgSchemaDialogueResult:
    rel_latest, rel_prev, beta_latest = labels
    schema_w, dlg_w = workers
    spec_by_label = {item[2]: item for item in schema_specs}
    schema_pw = (
        min(len(schema_specs) - 1, schema_w - 1) if len(schema_specs) >= 2 and schema_w > 1 else 0
    )
    dlg_pw = dlg_w if extract_dialogue and dlg_w > 1 else 0
    shared_pool = spawn_executor(max(schema_pw, dlg_pw)) if max(schema_pw, dlg_pw) > 0 else None
    failed = False
    try:
        with git_sessions() as sessions:
            snaps = [
                Snapshot(v, si, r := open_reader_from_spec(rs, sessions), r, False, v)
                for v, si, _, rs in schema_specs
            ]
            bg_tl = SnapshotTimeline(
                rel_snapshots=tuple(s for s in snaps if s.version.channel != "BETA"),
                beta_snapshots=tuple(s for s in snaps if s.version.channel == "BETA"),
                sessions=(),
            )
            resolved = resolve_active_schemas(
                bg_tl,
                out_dir=Path(schemas_dir),
                max_workers=schema_w,
                snapshots=tuple(snaps),
                core_boot=core_boot,
                executor=shared_pool if schema_pw > 0 else None,
            )
        mappings = {lbl: pair[0] for lbl, pair in resolved.items()}

        def _has_dlg(lbl: str | None) -> bool:
            return (
                lbl is not None
                and (m := mappings.get(lbl)) is not None
                and any(src in m.sources for src in DIALOGUE_SOURCES)
            )

        def _spec(lbl: str | None) -> DialogueSnapshotSpec | None:
            if lbl is None:
                return None
            ver, _, _, rs = spec_by_label[lbl]
            return DialogueSnapshotSpec(
                version_label=ver.label, reader_kind=rs.kind, path=rs.path, commit_sha=rs.commit_sha
            )

        filtered, active = _filter_dialogue_specs(
            MultiChannelDialogueSpecs(
                rel_latest=_spec(rel_latest),
                rel_previous=_spec(rel_prev),
                beta_latest=_spec(beta_latest),
            ),
            rel_ok=_has_dlg(rel_latest),
            rel_prev_ok=_has_dlg(rel_prev),
            beta_ok=_has_dlg(beta_latest),
        )
        stage_path: str | None = None
        if extract_dialogue and active and out_path is not None:
            stages = dp.extract_all_dialogue_stages_from_specs(
                filtered,
                schemas=mappings,
                substitutions=substitutions,
                preassemble=True,
                max_workers=dlg_w,
                executor=shared_pool if dlg_pw > 0 else None,
                preloaded_boot=core_boot,
            )
            stage_path = _dump_preassembled_stages(stages, out_path)
        return _BgSchemaDialogueResult(
            active_channels=active, filtered_specs=filtered, stage_path=stage_path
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
    for s in snapshots:
        if (rs := reader_to_spec(s.primary_reader)) is None:
            return None
        specs.append((s.version, s.seq_idx, mapping_version_label(s.version), rs))
    return tuple(specs)


def _patch_preassembled_payload(
    stage_path: str,
    channels: Sequence[Channel],
    doc_ids: ChannelDocIds,
    sub_ids: ChannelDocIds,
    prev_rel_tm: Mapping[Locale, Mapping[str, int]] | None,
) -> dict[Channel, DialogueBuildResult] | None:
    payload = load_msgpack(stage_path, _PreassembledDialoguePayload, unlink=True)
    out: dict[Channel, DialogueBuildResult] = {}
    has_rel = "REL" in channels
    for ch in channels:
        if (cp := payload.channels.get(ch)) is None:
            return None
        tm, sub = doc_ids[ch], sub_ids[ch]
        base = prev_rel_tm if ch == "REL" else (doc_ids.get("REL") if has_rel else None)
        patched = patch_preassembled_dialogue_result(
            cp.prebuilt_result,
            missing_keys=cp.missing_keys,
            doc_id_by_key_chs=tm["CHS"],
            doc_id_by_key_en=tm["EN"],
            subtitle_doc_id_by_key_chs=sub["CHS"],
            subtitle_doc_id_by_key_en=sub["EN"],
            previous_baseline=cp.previous_baseline,
            baseline_doc_id_by_key_chs=base["CHS"] if base is not None else None,
            baseline_doc_id_by_key_en=base["EN"] if base is not None else None,
            in_place=True,
        )
        if patched is None:
            return None
        out[ch] = patched
    return out


def _fmt_ver(code: int | None) -> str | None:
    return format_version(code) if code is not None else None


def _effective_channel(
    codes: Mapping[TextSource, int | None], *, dialogue: str | None = None
) -> bm.EffectiveLatestChannel:
    return bm.EffectiveLatestChannel(
        textmap=_fmt_ver(codes.get("TextMap")),
        readable=_fmt_ver(codes.get("Readable")),
        subtitle=_fmt_ver(codes.get("Subtitle")),
        dialogue=dialogue,
    )


def _extract_result_doc_ids(
    result: TextPipelineResult, channels: Sequence[Channel]
) -> tuple[
    dict[Channel, dict[Locale, dict[str, int]]], dict[Channel, dict[Locale, dict[str, int]]]
]:
    tm_by_ch: dict[Channel, dict[Locale, dict[str, int]]] = {}
    sub_by_ch: dict[Channel, dict[Locale, dict[str, int]]] = {}
    pre = {
        "REL": (result.latest_rel_textmap_doc_ids, result.latest_rel_subtitle_doc_ids),
        "BETA": (result.latest_beta_textmap_doc_ids, result.latest_beta_subtitle_doc_ids),
    }
    scan: set[Channel] = set()
    for ch in channels:
        tm_m, sub_m = pre[ch]
        if tm_m is not None:
            tm_by_ch[ch], sub_by_ch[ch] = tm_m, sub_m or {"CHS": {}, "EN": {}}
        else:
            tm_by_ch[ch] = {"CHS": {}, "EN": {}}
            sub_by_ch[ch] = {"CHS": {}, "EN": {}}
            scan.add(ch)
    if scan:
        s_rel, s_beta = "REL" in scan, "BETA" in scan
        for r in result.text_records:
            if r.text_source not in ("TextMap", "Subtitle"):
                continue
            tgt = tm_by_ch if r.text_source == "TextMap" else sub_by_ch
            if s_rel and r.in_latest_rel:
                tgt["REL"][r.locale][r.text_key] = r.doc_id
            if s_beta and r.in_latest_beta:
                tgt["BETA"][r.locale][r.text_key] = r.doc_id
    return tm_by_ch, sub_by_ch


def _has_dialogue_schema(schemas_root: Path, version: Version) -> bool:
    try:
        mapping = load_mapping_for_version(schemas_root, version)
    except FileNotFoundError:
        return False
    return any(src in mapping.sources for src in DIALOGUE_SOURCES)


def _resolve_filtered_dialogue_specs(
    timeline: SnapshotTimeline, schemas_root: Path
) -> tuple[MultiChannelDialogueSpecs, tuple[Channel, ...]]:
    raw = dp.resolve_dialogue_channel_specs(timeline)
    rel_ok = snapshot_has_dialogue_sources(timeline.latest_rel) and _has_dialogue_schema(
        schemas_root, timeline.latest_rel.version
    )
    beta_ok = (
        timeline.latest_beta is not None
        and snapshot_has_dialogue_sources(timeline.latest_beta)
        and _has_dialogue_schema(schemas_root, timeline.latest_beta.version)
    )
    rel_prev_ok = raw.rel_previous is not None and _has_dialogue_schema(
        schemas_root, parse_version(raw.rel_previous.version_label)
    )
    return _filter_dialogue_specs(raw, rel_ok=rel_ok, rel_prev_ok=rel_prev_ok, beta_ok=beta_ok)


def _copy_embedded_schemas(schemas_source: Path | None, staging_dir: Path) -> None:
    if schemas_source is None or not schemas_source.is_dir():
        return
    files = sorted(
        p
        for p in schemas_source.glob("*.json")
        if p.is_file() and not p.is_symlink() and not mf.is_ignored_bundle_file(p)
    )
    if not files:
        return
    target = staging_dir / bm.SCHEMAS_DIRNAME
    target.mkdir(parents=True, exist_ok=True)
    for src in files:
        shutil.copyfile(src, target / src.name)


def _complete_dialogue_stage(
    channels: tuple[Channel, ...],
    specs: MultiChannelDialogueSpecs,
    stage_path: str | None,
    doc_ids: ChannelDocIds,
    sub_ids: ChannelDocIds,
    prev_rel_tm: Mapping[Locale, Mapping[str, int]] | None,
    *,
    use_specs: bool,
    timeline: SnapshotTimeline,
    schemas_root: Path,
    substitutions: cm.SubstitutionTable,
    dialogue_workers: int,
) -> dict[Channel, DialogueBuildResult]:
    if not channels:
        return {}
    if (
        stage_path is not None
        and (
            patched := _patch_preassembled_payload(
                stage_path, channels, doc_ids, sub_ids, prev_rel_tm
            )
        )
        is not None
    ):
        return patched
    if use_specs:
        stages = dp.extract_all_dialogue_stages_from_specs(
            specs, schemas=schemas_root, substitutions=substitutions, max_workers=dialogue_workers
        )
    else:
        all_st = dp.extract_all_dialogue_stages(
            timeline,
            schemas=schemas_root,
            substitutions=substitutions,
            max_workers=dialogue_workers,
        )
        stages = {ch: all_st[ch] for ch in channels if ch in all_st}
    has_rel = "REL" in channels
    return {
        ch: dp.assemble_dialogue_stage(
            st,
            substitutions=substitutions,
            textmap_doc_ids=doc_ids[ch],
            subtitle_doc_ids=sub_ids[ch],
            baseline_textmap_doc_ids=prev_rel_tm
            if ch == "REL"
            else (doc_ids.get("REL") if has_rel else None),
        )
        for ch, st in stages.items()
    }


def _dialogue_ver(
    dlg_by_ch: Mapping[Channel, DialogueBuildResult], ch: Channel, label: str | None
) -> str | None:
    d = dlg_by_ch.get(ch)
    return label if d is not None and any(getattr(d, a) for a in _DLG_CONTENT_ATTRS) else None


def _build_bundle_from_pipeline_result(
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
    opts: _BuildOpts = _BuildOpts(),
) -> bm.Manifest:
    resolved = (
        opts.concurrency if opts.concurrency is not None else resolve_build_concurrency(workers)
    )
    should_defer = (
        (not resolved.dialogue_overlap) if opts.defer_dialogue is None else opts.defer_dialogue
    )
    mem = detect_memory_bytes()
    high_mem = mem is not None and mem >= _HIGH_MEMORY_BYTES
    total = opts.stage_total or (opts.stage_offset + (4 if pack_path is not None else 3))
    bundle_dir = Path(out_dir).resolve()
    staging_dir = _make_staging_dir(bundle_dir)
    sqlite_path = staging_dir / bm.SQLITE_FILENAME
    staged_archive: Path | None = None
    ver_labels = (
        _fmt_ver(result.latest_rel_code),
        _fmt_ver(result.previous_rel_code),
        _fmt_ver(result.latest_beta_code),
        _fmt_ver(result.previous_beta_base_code),
    )
    eff_rel, eff_beta = dict(result.effective_latest_rel), dict(result.effective_latest_beta)
    has_beta = result.latest_beta_code is not None
    dlg_by_ch = sw.normalize_dialogue_input(dialogue)
    target_chs: tuple[Channel, ...] = opts.dialogue_channels or tuple(
        ch for ch in CHANNELS if ch == "REL" or has_beta
    )

    try:
        has_dlg = bool(dlg_by_ch) or dialogue_builder is not None
        _emit(
            on_stage,
            opts.stage_offset + 1,
            total,
            "Writing SQLite and dialogue" if has_dlg else "Writing SQLite",
        )
        can_overlap = (
            not should_defer
            and high_mem
            and resolved.workers >= 4
            and resolved.tantivy_workers > 1
            and len(result.distinct_texts) >= _OVERLAP_TANTIVY_MIN_DOCS
        )
        with contextlib.ExitStack() as build_stack:
            session: OverlappedTantivySession | None = (
                build_stack.enter_context(
                    start_overlapped_tantivy(
                        staging_dir,
                        result.distinct_texts,
                        heap_size=heap_size,
                        num_threads=num_threads,
                        concurrency=resolved,
                    )
                )
                if can_overlap
                else None
            )
            if not should_defer and not dlg_by_ch and dialogue_builder is not None:
                dlg_by_ch = dialogue_builder(*_extract_result_doc_ids(result, target_chs))
                dialogue_builder = None
            deferred = dialogue_builder if not dlg_by_ch else None
            single_pass = deferred is None

            prep_text: sw.PreparedTextWriteData | None = None
            prep_dlg: sw.PreparedDialogueWriteData | None = None
            if session is not None:
                prep_dlg = sw.prepare_dialogue_write_data(dlg_by_ch)
                session.start_alpha_merge()
                prep_text = sw.prepare_text_write_data(
                    text_records=result.text_records,
                    excel_files=result.excel_files,
                    excel_refs=result.excel_refs,
                    excel_file_contents=result.excel_file_contents,
                    excel_diffs=result.excel_diffs,
                    dialogue_result=dlg_by_ch,
                    populate_ref_kinds=True,
                    prepared_dialogue=prep_dlg,
                    rec_shard_targets=session.rec_shard_targets,
                )
                meta_path, dlg_bkts = index_stream.prepare_in_memory_stream_data_with_buckets(
                    session.tmp_dir,
                    changelog_entries=result.changelog_entries,
                    prepared_text=prep_text,
                    prepared_dialogue=prep_dlg,
                    shard_ranges_by_locale=session.shard_ranges_by_locale,
                )
                session.dispatch_tokenizers(meta_path, dlg_bkts)

            conn, tmp_path = sw.open_sqlite_staging(sqlite_path)
            dlg_pruned = False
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
                    dialogue_result=dlg_by_ch if single_pass else None,
                    populate_ref_kinds=True if single_pass else None,
                    prepared=prep_text,
                )
                del result
                prep_text = None
                if not high_mem:
                    gc.collect()
                if deferred is not None:
                    conn.execute("PRAGMA shrink_memory")
                    dlg_by_ch = deferred(
                        {
                            ch: dp.read_channel_doc_ids(conn, ch, bm.TEXT_SOURCE_TEXTMAP)
                            for ch in target_chs
                        },
                        {
                            ch: dp.read_channel_doc_ids(conn, ch, bm.TEXT_SOURCE_SUBTITLE)
                            for ch in target_chs
                        },
                    )
                effective_latest = bm.EffectiveLatest(
                    rel=_effective_channel(
                        eff_rel, dialogue=_dialogue_ver(dlg_by_ch, "REL", ver_labels[0])
                    ),
                    beta=(
                        _effective_channel(
                            eff_beta, dialogue=_dialogue_ver(dlg_by_ch, "BETA", ver_labels[2])
                        )
                        if has_beta
                        else None
                    ),
                )
                if dlg_by_ch:
                    sw.write_dialogue_tables(conn, dlg_by_ch, prepared=prep_dlg)
                    del dlg_by_ch
                    prep_dlg = None
                    if not high_mem:
                        gc.collect()
                    if not single_pass:
                        sw.prune_dialogue_excel_overlap(conn)
                        dlg_pruned = True
                else:
                    prep_dlg = None
            except BaseException:
                conn.close()
                tmp_path.unlink(missing_ok=True)
                raise

            sw.finalize_sqlite(
                conn,
                tmp_path,
                sqlite_path,
                prune_overlap=not single_pass and not dlg_pruned,
                ref_kinds_populated=single_pass,
                threads=resolved.sqlite_threads,
            )

            resolved_stats: tuple[list[bm.VersionRow], bm.BundleCounts] | None = None
            archive_target = Path(pack_path) if pack_path is not None else None
            with contextlib.ExitStack() as post_stack:
                sha_fut: Future[str] | None = None
                stats_fut: Future[tuple[list[bm.VersionRow], bm.BundleCounts]] | None = None
                if resolved.workers > 1:
                    bg_pool = post_stack.enter_context(_managed_threads(2 if on_stats else 1))
                    sha_fut = bg_pool.submit(mf.compute_file_sha256, sqlite_path)
                    if on_stats is not None:
                        stats_fut = bg_pool.submit(mf.read_sqlite_stats, sqlite_path)
                _emit(on_stage, opts.stage_offset + 2, total, "Building Tantivy indexes")
                if session is not None:
                    session.finish()
                    session.close()
                else:
                    build_tantivy_indexes(
                        staging_dir,
                        sqlite_path,
                        heap_size=heap_size,
                        num_threads=num_threads,
                        max_workers=resolved.tantivy_workers,
                    )
                _emit(on_stage, opts.stage_offset + 3, total, "Writing manifest and checksums")
                _copy_embedded_schemas(opts.schemas_embed_dir, staging_dir)
                manifest = mf.build_manifest(
                    bundle_dir=staging_dir,
                    latest_rel=ver_labels[0],
                    previous_rel=ver_labels[1],
                    latest_beta=ver_labels[2],
                    previous_beta_base=ver_labels[3],
                    effective_latest=effective_latest,
                    built_at_utc=built_at_utc,
                    precomputed_sha256={bm.SQLITE_FILENAME: sha_fut.result()}
                    if sha_fut is not None
                    else None,
                    max_workers=resolved.manifest_workers,
                )
                mf.write_manifest(staging_dir, manifest)
                if archive_target is not None:
                    _emit(on_stage, opts.stage_offset + 4, total, "Packing .tar.zst archive")
                    staged_archive = stage_bundle_archive(
                        staging_dir, archive_target, nb_workers=resolved.archive_workers
                    )
                if on_stats is not None:
                    resolved_stats = (
                        stats_fut.result()
                        if stats_fut is not None
                        else mf.read_sqlite_stats(sqlite_path)
                    )

        replace_dir(staging_dir, bundle_dir)
        if staged_archive is not None and archive_target is not None:
            staged_archive.replace(archive_target)
            staged_archive = None
        if opts.schemas_swap is not None:
            replace_dir(*opts.schemas_swap)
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
        r_sch, r_out = Path(schemas_out_dir).resolve(), Path(out_dir).resolve()
        if r_sch == r_out or r_sch.is_relative_to(r_out):
            raise ValueError(f"schemas_out_dir cannot be inside or equal to out_dir: {r_sch}")
    if async_dialogue_min_docs < 0:
        raise ValueError("async_dialogue_min_docs must be non-negative")

    concurrency = resolve_build_concurrency(workers)
    total = 7 if pack_path is not None else 6
    substitutions = load_substitutions(substitutions_path)
    schemas_staging: Path | None = None
    schemas_swap: tuple[Path, Path] | None = None
    dialogue_pool: ProcessPoolExecutor | None = None
    text_pool: ProcessPoolExecutor | None = None
    bg_future: Future[_BgSchemaDialogueResult] | None = None

    failed = False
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

            split = (
                schemas_dir is None and concurrency.dialogue_overlap and active_specs is not None
            )
            prev_rel_tm: dict[Locale, dict[str, int]] | None = None
            text_schemas: Path | Mapping[str, FieldMapping] = schemas_root
            preloaded_boot: dict[Channel, CoreSchemaBootData] | None = None
            filtered_specs = MultiChannelDialogueSpecs()
            active_channels: tuple[Channel, ...] = ()
            can_spec = True
            defer_dialogue = False

            def _stage_path() -> str:
                tmp = stack.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="homodgcat_dlg_stage_", ignore_cleanup_errors=True
                    )
                )
                return str(Path(tmp) / "dialogue_stage.msgpack")

            if split:
                assert active_specs is not None
                _emit(on_stage, 2, total, "Resolving active schemas")
                core_snaps: tuple[Snapshot, ...] = (
                    (timeline.latest_rel, timeline.latest_beta)
                    if timeline.latest_beta is not None
                    else (timeline.latest_rel,)
                )
                tp_w = (
                    1
                    if len(timeline.snapshots) <= 1
                    else max(1, min(concurrency.text_workers, len(timeline.snapshots)))
                )
                warmups: list[Future[None]] = []
                if tp_w > 1:
                    text_pool = spawn_executor(tp_w)
                    warmups = [
                        text_pool.submit(_noop_warmup)
                        for _ in range(max(0, tp_w - max(0, len(core_snaps) - 1)))
                    ]
                boot_map = resolve_core_active_schemas_with_boot(
                    timeline,
                    out_dir=None,
                    snapshots=core_snaps,
                    max_workers=concurrency.schema_workers,
                    executor=text_pool,
                )
                for wf in warmups:
                    wf.result()
                text_schemas = {lbl: b.mapping for lbl, b in boot_map.items()}
                preloaded_boot = {
                    "REL": boot_map[mapping_version_label(timeline.latest_rel.version)]
                }
                if timeline.latest_beta is not None:
                    preloaded_boot["BETA"] = boot_map[
                        mapping_version_label(timeline.latest_beta.version)
                    ]
                want_ov = _should_overlap_dialogue(timeline, async_dialogue_min_docs)
                _emit(on_stage, 3, total, "Running text pipeline")
                dialogue_pool = _spawn_single_bg_pool()
                labels = (
                    mapping_version_label(timeline.latest_rel.version),
                    mapping_version_label(timeline.previous_rel.version)
                    if timeline.previous_rel
                    else None,
                    mapping_version_label(timeline.latest_beta.version)
                    if timeline.latest_beta
                    else None,
                )
                bg_future = dialogue_pool.submit(
                    _resolve_schemas_and_extract_dialogue_worker,
                    active_specs,
                    labels,
                    boot_map,
                    str(schemas_root.resolve()),
                    (concurrency.schema_workers, concurrency.dialogue_workers),
                    want_ov,
                    substitutions,
                    _stage_path() if want_ov else None,
                )
                del boot_map
            else:
                if schemas_dir is None:
                    _emit(on_stage, 2, total, "Resolving active schemas")
                    resolve_active_schemas(
                        timeline, out_dir=schemas_root, max_workers=concurrency.schema_workers
                    )
                else:
                    _emit(on_stage, 2, total, "Loading schemas")
                filtered_specs, active_channels = _resolve_filtered_dialogue_specs(
                    timeline, schemas_root
                )
                can_spec = (
                    "REL" not in active_channels or filtered_specs.rel_latest is not None
                ) and ("BETA" not in active_channels or filtered_specs.beta_latest is not None)
                allow_ov = concurrency.dialogue_overlap or (
                    workers is None and async_dialogue_min_docs <= 1
                )
                want_ov = (
                    bool(active_channels)
                    and can_spec
                    and allow_ov
                    and _should_overlap_dialogue(timeline, async_dialogue_min_docs)
                )
                defer_dialogue = not want_ov and not concurrency.dialogue_overlap
                _emit(on_stage, 3, total, "Running text pipeline")
                if want_ov:
                    dialogue_pool = _spawn_single_bg_pool()
                    bg_future = dialogue_pool.submit(
                        _extract_dialogue_stage_worker,
                        filtered_specs,
                        active_channels,
                        str(schemas_root.resolve()),
                        substitutions,
                        _stage_path(),
                        concurrency.dialogue_workers,
                    )

            dialogue_builder: DialogueBuilderHook | None = None
            if split or active_channels:

                def _build_dialogue(
                    doc_ids: ChannelDocIds, sub_ids: ChannelDocIds
                ) -> dict[Channel, DialogueBuildResult]:
                    nonlocal bg_future, dialogue_pool, prev_rel_tm
                    try:
                        chs, specs, spath = active_channels, filtered_specs, None
                        if bg_future is not None:
                            fut, bg_p = bg_future, dialogue_pool
                            bg_future = dialogue_pool = None
                            try:
                                bg_res = fut.result()
                            finally:
                                if bg_p is not None:
                                    bg_p.shutdown(wait=True)
                            chs, specs, spath = (
                                bg_res.active_channels,
                                bg_res.filtered_specs,
                                bg_res.stage_path,
                            )
                        return _complete_dialogue_stage(
                            chs,
                            specs,
                            spath,
                            doc_ids,
                            sub_ids,
                            prev_rel_tm,
                            use_specs=split or can_spec,
                            timeline=timeline,
                            schemas_root=schemas_root,
                            substitutions=substitutions,
                            dialogue_workers=concurrency.dialogue_workers,
                        )
                    finally:
                        prev_rel_tm = None
                        timeline.close()

                dialogue_builder = _build_dialogue

            try:
                text_result = run_text_pipeline(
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
            prev_rel_tm = text_result.previous_rel_textmap_doc_ids
            if preloaded_boot is not None:
                preloaded_boot.clear()
            if dialogue_builder is None:
                timeline.close()

            manifest = _build_bundle_from_pipeline_result(
                text_result,
                out_dir,
                dialogue_builder=dialogue_builder,
                pack_path=pack_path,
                heap_size=heap_size,
                num_threads=num_threads,
                on_stage=on_stage,
                on_stats=on_stats,
                opts=_BuildOpts(
                    dialogue_channels=() if split else active_channels,
                    concurrency=concurrency,
                    defer_dialogue=defer_dialogue,
                    stage_offset=3,
                    stage_total=total,
                    schemas_embed_dir=schemas_root,
                    schemas_swap=schemas_swap,
                ),
            )
            schemas_staging = None
            return manifest
        except BaseException:
            failed = True
            raise
        finally:
            for pool in (text_pool, dialogue_pool):
                if pool is not None:
                    pool.shutdown(wait=True, cancel_futures=failed)
            if failed and schemas_staging is not None:
                shutil.rmtree(schemas_staging, ignore_errors=True)
