from __future__ import annotations

import contextlib
import gc
import multiprocessing
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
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
from homodgcat.core.resources import detect_memory_bytes, resolve_build_concurrency
from homodgcat.core.types import Channel, Locale, TextSource
from homodgcat.core.version import Version, format_version
from homodgcat.dialogue import models as dm
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue.assembler import patch_preassembled_dialogue_result
from homodgcat.pipeline import index_stream
from homodgcat.pipeline import sqlite_writer as sw
from homodgcat.pipeline.tantivy_writer import OverlappedTantivySession, build_tantivy_indexes
from homodgcat.schemas import helpers as sh
from homodgcat.schemas import loader as sl
from homodgcat.schemas import models as sm
from homodgcat.schemas import resolver as sr
from homodgcat.sources import timeline as tl
from homodgcat.text.models import TextPipelineResult
from homodgcat.text.pipeline import run_text_pipeline

type ChannelDocIds = Mapping[Channel, Mapping[Locale, Mapping[str, int]]]
type DialogueInput = Mapping[Channel, dm.DialogueBuildResult] | dm.DialogueBuildResult | None
type DialogueBuilderHook = Callable[
    [ChannelDocIds, ChannelDocIds], dict[Channel, dm.DialogueBuildResult]
]
type StageCallback = Callable[[int, int, str], None]
type StatsCallback = Callable[[list[bm.VersionRow], bm.BundleCounts], None]
type _ActiveSpec = tuple[Version, int, str, tl.SnapshotReaderSpec]
type _PreEntry = tuple[dm.DialogueBuildResult, tuple[str, ...], dm.DialogueBaselineSnapshot | None]

DEFAULT_ASYNC_DIALOGUE_MIN_DOCS = 10_000
_DEFAULT_TANTIVY_HEAP_SIZE = 512_000_000
_DEFAULT_TANTIVY_NUM_THREADS = 0
_DLG_ATTRS: Final = (
    "collections",
    "chapters",
    "quests",
    "quest_subtitles",
    "conversations",
    "dialogue_lines",
    "speakers",
    "activities",
)


class _PreassembledPayload(msgspec.Struct, frozen=True):
    channels: dict[Channel, _PreEntry]


def _noop_warmup() -> None:
    return None


def _make_staging_dir(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target, "build")
    staging.mkdir(parents=True, exist_ok=False)
    return staging


def _tmp_dir(stack: contextlib.ExitStack, prefix: str) -> Path:
    return Path(
        stack.enter_context(tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True))
    )


def _bg_schema_dialogue_worker(
    schema_specs: tuple[_ActiveSpec, ...],
    labels: tuple[str, str | None, str | None],
    core_boot: dict[str, sm.CoreSchemaBootData],
    schemas_dir: str,
    workers: tuple[int, int],
    substitutions: cm.SubstitutionTable,
    out_path: str | None,
) -> tuple[tuple[Channel, ...], str | None]:
    rel_l, rel_p, beta_l = labels
    schema_w, dlg_w = workers
    by_lbl = {item[2]: item for item in schema_specs}
    spw = min(len(schema_specs) - 1, schema_w - 1) if len(schema_specs) >= 2 and schema_w > 1 else 0
    dpw = dlg_w if out_path is not None and dlg_w > 1 else 0
    pool = spawn_executor(max(spw, dpw)) if max(spw, dpw) > 0 else None
    failed = False
    try:
        with tl.git_sessions() as sessions:
            snaps = tuple(
                tl.Snapshot(v, si, r := tl.open_reader_from_spec(rs, sessions), r, False, v)
                for v, si, _, rs in schema_specs
            )
            bg_tl = tl.SnapshotTimeline(
                rel_snapshots=tuple(s for s in snaps if s.version.channel != "BETA"),
                beta_snapshots=tuple(s for s in snaps if s.version.channel == "BETA"),
                sessions=(),
            )
            resolved = sr.resolve_active_schemas(
                bg_tl,
                out_dir=Path(schemas_dir),
                max_workers=schema_w,
                snapshots=snaps,
                core_boot=core_boot,
                executor=pool if spw > 0 else None,
            )
        mappings = {lbl: pair[0] for lbl, pair in resolved.items()}

        def _spec(lbl: str | None) -> dm.DialogueSnapshotSpec | None:
            if (
                lbl
                and (m := mappings.get(lbl))
                and any(s in m.sources for s in sm.DIALOGUE_SOURCES)
            ):
                ver, _, _, rs = by_lbl[lbl]
                return dm.DialogueSnapshotSpec(
                    version_label=ver.label,
                    reader_kind=rs.kind,
                    path=rs.path,
                    commit_sha=rs.commit_sha,
                )
            return None

        rel_s, beta_s = _spec(rel_l), _spec(beta_l)
        active = tuple(ch for ch, sp in (("REL", rel_s), ("BETA", beta_s)) if sp is not None)
        stage_path: str | None = None
        if out_path is not None and active:
            filtered = dm.MultiChannelDialogueSpecs(
                rel_latest=rel_s, rel_previous=_spec(rel_p) if rel_s else None, beta_latest=beta_s
            )
            with dm.suspend_gc():
                stages = dp.extract_all_dialogue_stages_from_specs(
                    filtered,
                    schemas=mappings,
                    substitutions=substitutions,
                    preassemble=True,
                    max_workers=dlg_w,
                    executor=pool if dpw > 0 else None,
                    preloaded_boot=core_boot,
                )
                payload = {
                    ch: (st.prebuilt_result, st.preassembled_missing_keys, st.previous_baseline)
                    for ch, st in stages.items()
                    if st.prebuilt_result is not None
                }
                if len(payload) != len(stages):
                    raise RuntimeError("Preassembled dialogue missing result")
                stage_path = dump_msgpack(out_path, _PreassembledPayload(payload))
        return active, stage_path
    except BaseException:
        failed = True
        raise
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=failed)


def _patch_preassembled_stage(
    stage_path: str,
    channels: tuple[Channel, ...],
    doc_ids: ChannelDocIds,
    sub_ids: ChannelDocIds,
    base_by_ch: Mapping[Channel, Mapping[Locale, Mapping[str, int]] | None],
) -> dict[Channel, dm.DialogueBuildResult] | None:
    payload = load_msgpack(stage_path, _PreassembledPayload, unlink=True).channels
    patched_out: dict[Channel, dm.DialogueBuildResult] = {}
    for ch in channels:
        if (entry := payload.get(ch)) is None:
            return None
        prebuilt, missing, prev_base = entry
        tm, sub, base = doc_ids[ch], sub_ids[ch], base_by_ch.get(ch)
        patched = patch_preassembled_dialogue_result(
            prebuilt,
            missing_keys=missing,
            doc_id_by_key_chs=tm["CHS"],
            doc_id_by_key_en=tm["EN"],
            subtitle_doc_id_by_key_chs=sub["CHS"],
            subtitle_doc_id_by_key_en=sub["EN"],
            previous_baseline=prev_base,
            baseline_doc_id_by_key_chs=base["CHS"] if base else None,
            baseline_doc_id_by_key_en=base["EN"] if base else None,
            in_place=True,
        )
        if patched is None:
            return None
        patched_out[ch] = patched
    return patched_out


def _fmt_ver(code: int | None) -> str | None:
    return format_version(code) if code is not None else None


def _effective_channel(
    codes: Mapping[TextSource, int | None],
    dlg_by_ch: Mapping[Channel, dm.DialogueBuildResult],
    ch: Channel,
    label: str | None,
) -> bm.EffectiveLatestChannel:
    d = dlg_by_ch.get(ch)
    has_dlg = d is not None and any(getattr(d, a) for a in _DLG_ATTRS)
    return bm.EffectiveLatestChannel(
        textmap=_fmt_ver(codes.get("TextMap")),
        readable=_fmt_ver(codes.get("Readable")),
        subtitle=_fmt_ver(codes.get("Subtitle")),
        dialogue=label if has_dlg else None,
    )


def _extract_result_doc_ids(
    result: TextPipelineResult, channels: Sequence[Channel]
) -> tuple[ChannelDocIds, ChannelDocIds]:
    tm: dict[Channel, dict[Locale, dict[str, int]]] = {}
    sub: dict[Channel, dict[Locale, dict[str, int]]] = {}
    scan: set[Channel] = set()
    for ch, t_m, s_m in (
        ("REL", result.latest_rel_textmap_doc_ids, result.latest_rel_subtitle_doc_ids),
        ("BETA", result.latest_beta_textmap_doc_ids, result.latest_beta_subtitle_doc_ids),
    ):
        if ch in channels:
            if t_m is None:
                scan.add(ch)
            tm[ch] = t_m if t_m is not None else {"CHS": {}, "EN": {}}
            sub[ch] = s_m if s_m is not None else {"CHS": {}, "EN": {}}
    if scan:
        s_rel, s_beta = "REL" in scan, "BETA" in scan
        for r in result.text_records:
            if r.text_source in ("TextMap", "Subtitle"):
                tgt = tm if r.text_source == "TextMap" else sub
                if s_rel and r.in_latest_rel:
                    tgt["REL"][r.locale][r.text_key] = r.doc_id
                if s_beta and r.in_latest_beta:
                    tgt["BETA"][r.locale][r.text_key] = r.doc_id
    return tm, sub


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
    schemas_dir: str | Path | None = None,
) -> bm.Manifest:
    resolved = resolve_build_concurrency(workers)
    high_mem = (mem := detect_memory_bytes()) is not None and mem >= (16 << 30)
    total = 4 if pack_path is not None else 3
    bundle_dir = Path(out_dir).resolve()
    staging_dir = _make_staging_dir(bundle_dir)
    sqlite_path = staging_dir / bm.SQLITE_FILENAME
    staged_archive: Path | None = None
    v_rel, v_prev = _fmt_ver(result.latest_rel_code), _fmt_ver(result.previous_rel_code)
    v_beta, v_bbase = _fmt_ver(result.latest_beta_code), _fmt_ver(result.previous_beta_base_code)
    eff_rel, eff_beta = result.effective_latest_rel, result.effective_latest_beta
    has_beta = result.latest_beta_code is not None
    dlg_by_ch = sw.normalize_dialogue_input(dialogue)
    target_chs: tuple[Channel, ...] = ("REL", "BETA") if has_beta else ("REL",)
    embed_dir = Path(schemas_dir) if schemas_dir is not None else None

    def _emit(step: int, lbl: str) -> None:
        if on_stage is not None:
            on_stage(step, total, lbl)

    try:
        stage1 = (
            "Writing SQLite and dialogue" if (dlg_by_ch or dialogue_builder) else "Writing SQLite"
        )
        _emit(1, stage1)
        can_overlap = (
            high_mem
            and resolved.workers >= 4
            and resolved.tantivy_workers > 1
            and len(result.distinct_texts) >= 1_000
        )
        with contextlib.ExitStack() as build_stack:
            ver_spans = sw.prepare_version_spans(
                result.versions, result.distinct_texts, result.text_records, result.excel_files
            )
            session: OverlappedTantivySession | None = None
            if can_overlap:
                session = build_stack.enter_context(
                    OverlappedTantivySession(
                        staging_dir,
                        result.distinct_texts,
                        ver_spans,
                        heap_size=heap_size,
                        num_threads=num_threads,
                        concurrency=resolved,
                    )
                )
            conn, tmp_path = sw.open_sqlite_staging(sqlite_path)
            try:
                static_written = False
                with sw.sqlite_transaction(conn):
                    if not dlg_by_ch and dialogue_builder is not None:
                        sw.write_static_text_tables(
                            conn, result.versions, result.distinct_texts, ver_spans
                        )
                        static_written = True
                        if session is not None:
                            session.start_alpha_merge()
                        dlg_by_ch = dialogue_builder(*_extract_result_doc_ids(result, target_chs))
                    prep_dlg = None
                    if session is not None:
                        prep_dlg = sw.prepare_dialogue_write_data(dlg_by_ch)
                        session.start_alpha_merge()
                    prep_text = sw.prepare_text_write_data(
                        versions=result.versions,
                        distinct_texts=result.distinct_texts,
                        text_records=result.text_records,
                        excel_files=result.excel_files,
                        excel_refs=result.excel_refs,
                        excel_file_contents=result.excel_file_contents,
                        excel_diffs=result.excel_diffs,
                        dialogue_result=dlg_by_ch,
                        populate_ref_kinds=True,
                        prepared_dialogue=prep_dlg,
                        rec_shard_targets=session.rec_shard_targets
                        if session is not None
                        else None,
                        pre_version_spans=ver_spans,
                    )
                    if session is not None:
                        meta_path, dlg_bkts = (
                            index_stream.prepare_in_memory_stream_data_with_buckets(
                                session.tmp_dir,
                                changelog_entries=result.changelog_entries,
                                prepared_text=prep_text,
                                prepared_dialogue=prep_dlg,
                                shard_ranges_by_locale=session.shard_ranges_by_locale,
                            )
                        )
                        session.dispatch_tokenizers(meta_path, dlg_bkts)
                    sw.write_text_tables(
                        conn,
                        versions=result.versions,
                        distinct_texts=result.distinct_texts,
                        readable_titles=result.readable_titles,
                        changelog_entries=result.changelog_entries,
                        prepared=prep_text,
                        static_written=static_written,
                        in_transaction=True,
                    )
                del result
                prep_text = None
                ver_spans = None
                if not high_mem:
                    gc.collect()
                effective_latest = bm.EffectiveLatest(
                    rel=_effective_channel(eff_rel, dlg_by_ch, "REL", v_rel),
                    beta=_effective_channel(eff_beta, dlg_by_ch, "BETA", v_beta)
                    if has_beta
                    else None,
                )
                if dlg_by_ch:
                    sw.write_dialogue_tables(conn, dlg_by_ch, prepared=prep_dlg)
                    del dlg_by_ch
                prep_dlg = None
                if not high_mem:
                    gc.collect()
            except BaseException:
                conn.close()
                tmp_path.unlink(missing_ok=True)
                raise

            sw.finalize_sqlite(
                conn,
                tmp_path,
                sqlite_path,
                prune_overlap=False,
                ref_kinds_populated=True,
                threads=resolved.sqlite_threads,
            )

            resolved_stats: tuple[list[bm.VersionRow], bm.BundleCounts] | None = None
            archive_target = Path(pack_path) if pack_path is not None else None
            bg = (
                build_stack.enter_context(ThreadPoolExecutor(max_workers=2 if on_stats else 1))
                if resolved.workers > 1
                else None
            )
            sha_fut = bg.submit(mf.compute_file_sha256, sqlite_path) if bg else None
            stats_fut = bg.submit(mf.read_sqlite_stats, sqlite_path) if bg and on_stats else None
            _emit(2, "Building Tantivy indexes")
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
            _emit(3, "Writing manifest and checksums")
            if embed_dir is not None and embed_dir.is_dir():
                files = sorted(
                    p
                    for p in embed_dir.glob("*.json")
                    if p.is_file() and not p.is_symlink() and not mf.is_ignored_bundle_file(p)
                )
                if files:
                    (sch_tgt := staging_dir / bm.SCHEMAS_DIRNAME).mkdir(parents=True, exist_ok=True)
                    for src in files:
                        shutil.copyfile(src, sch_tgt / src.name)
            manifest = mf.build_manifest(
                bundle_dir=staging_dir,
                latest_rel=v_rel,
                previous_rel=v_prev,
                latest_beta=v_beta,
                previous_beta_base=v_bbase,
                effective_latest=effective_latest,
                built_at_utc=built_at_utc,
                precomputed_sha256={bm.SQLITE_FILENAME: sha_fut.result()} if sha_fut else None,
                max_workers=resolved.manifest_workers,
            )
            mf.write_manifest(staging_dir, manifest)
            if archive_target is not None:
                _emit(4, "Packing .tar.zst archive")
                staged_archive = stage_bundle_archive(
                    staging_dir, archive_target, nb_workers=resolved.archive_workers
                )
            if on_stats is not None:
                resolved_stats = (
                    stats_fut.result() if stats_fut else mf.read_sqlite_stats(sqlite_path)
                )

        replace_dir(staging_dir, bundle_dir)
        if staged_archive is not None and archive_target is not None:
            staged_archive.replace(archive_target)
    except BaseException:
        if staged_archive is not None:
            staged_archive.unlink(missing_ok=True)
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    if on_stats is not None and resolved_stats is not None:
        on_stats(*resolved_stats)
    return manifest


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
    total, substitutions = 7 if pack_path is not None else 6, load_substitutions(substitutions_path)
    schemas_swap: tuple[Path, Path] | None = None
    dialogue_pool: ProcessPoolExecutor | None = None
    text_pool: ProcessPoolExecutor | None = None
    bg_future: Future[tuple[tuple[Channel, ...], str | None]] | None = None
    failed = False

    def _emit(step: int, label: str) -> None:
        if on_stage is not None:
            on_stage(step, total, label)

    with contextlib.ExitStack() as stack:
        try:
            _emit(1, "Loading timeline")
            timeline = stack.enter_context(
                tl.load_timeline(sources_path, registry_path=registry_path)
            )
            if schemas_dir is not None:
                schemas_root = Path(schemas_dir)
            elif schemas_out_dir is not None:
                target = Path(schemas_out_dir).resolve()
                schemas_root = _make_staging_dir(target)
                schemas_swap = (schemas_root, target)
            else:
                schemas_root = _tmp_dir(stack, "homodgcat_schemas_")
            active_specs: tuple[_ActiveSpec, ...] | None = None
            if schemas_dir is None and concurrency.dialogue_overlap:
                spec_list: list[_ActiveSpec] = []
                for s in sr.active_schema_snapshots(timeline):
                    if (rs := tl.reader_to_spec(s.primary_reader)) is None:
                        break
                    spec_list.append(
                        (s.version, s.seq_idx, sl.mapping_version_label(s.version), rs)
                    )
                else:
                    active_specs = tuple(spec_list)

            prev_rel_tm: dict[Locale, dict[str, int]] | None = None
            text_schemas: Path | Mapping[str, sm.FieldMapping] = schemas_root
            preloaded_boot: dict[Channel, sm.CoreSchemaBootData] | None = None
            active_channels: tuple[Channel, ...] = ()

            if active_specs is not None:
                _emit(2, "Resolving active schemas")
                core_snaps = tuple(
                    s for s in (timeline.latest_rel, timeline.latest_beta) if s is not None
                )
                warmups: list[Future[None]] = []
                if (tp_w := max(1, min(concurrency.text_workers, len(timeline.snapshots)))) > 1:
                    text_pool = spawn_executor(tp_w)
                    n_warm = max(0, tp_w - len(core_snaps) + 1)
                    warmups = [text_pool.submit(_noop_warmup) for _ in range(n_warm)]
                boot_map = sr.resolve_core_active_schemas_with_boot(
                    timeline,
                    out_dir=None,
                    snapshots=core_snaps,
                    max_workers=concurrency.schema_workers,
                    executor=text_pool,
                )
                for wf in warmups:
                    wf.result()
                text_schemas = {lbl: b.mapping for lbl, b in boot_map.items()}
                ml = sl.mapping_version_label
                rel_lbl = ml(timeline.latest_rel.version)
                beta_lbl = ml(timeline.latest_beta.version) if timeline.latest_beta else None
                prev_lbl = ml(timeline.previous_rel.version) if timeline.previous_rel else None
                preloaded_boot = {"REL": boot_map[rel_lbl]}
                if beta_lbl:
                    preloaded_boot["BETA"] = boot_map[beta_lbl]
                eb_cnt = len(timeline.latest_rel.list_files("ExcelBinOutput"))
                want_ov = async_dialogue_min_docs <= 1 or (
                    async_dialogue_min_docs <= 1_000_000
                    and (len(timeline.snapshots) >= 6 or eb_cnt >= 100)
                )
                out_p = (
                    f"{_tmp_dir(stack, 'homodgcat_dlg_stage_')}/dialogue_stage.msgpack"
                    if want_ov
                    else None
                )
                dialogue_pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=configure_worker_logging,
                    initargs=(current_log_level(),),
                    max_tasks_per_child=1,
                )
                bg_future = dialogue_pool.submit(
                    _bg_schema_dialogue_worker,
                    active_specs,
                    (rel_lbl, prev_lbl, beta_lbl),
                    boot_map,
                    str(schemas_root.resolve()),
                    (concurrency.schema_workers, concurrency.dialogue_workers),
                    substitutions,
                    out_p,
                )
                del boot_map
            else:
                _emit(2, "Resolving active schemas" if schemas_dir is None else "Loading schemas")
                if schemas_dir is None:
                    sr.resolve_active_schemas(
                        timeline, out_dir=schemas_root, max_workers=concurrency.schema_workers
                    )
                chs: list[Channel] = []
                for ch, snap in (("REL", timeline.latest_rel), ("BETA", timeline.latest_beta)):
                    if snap is not None and sh.snapshot_has_dialogue_sources(snap):
                        with contextlib.suppress(FileNotFoundError):
                            srcs = sl.load_mapping_for_version(schemas_root, snap.version).sources
                            if any(s in srcs for s in sm.DIALOGUE_SOURCES):
                                chs.append(ch)
                active_channels = tuple(chs)
            _emit(3, "Running text pipeline")

            dialogue_builder: DialogueBuilderHook | None = None
            if active_specs is not None or active_channels:

                def _build_dialogue(
                    doc_ids: ChannelDocIds, sub_ids: ChannelDocIds
                ) -> dict[Channel, dm.DialogueBuildResult]:
                    nonlocal bg_future, dialogue_pool, prev_rel_tm
                    try:
                        chs_run, spath = active_channels, None
                        if bg_future is not None:
                            fut, bg_p = bg_future, dialogue_pool
                            bg_future = dialogue_pool = None
                            try:
                                chs_run, spath = fut.result()
                            finally:
                                if bg_p is not None:
                                    bg_p.shutdown(wait=True)
                        if not chs_run:
                            return {}
                        base_by_ch: dict[Channel, Mapping[Locale, Mapping[str, int]] | None] = {
                            "REL": prev_rel_tm,
                            "BETA": doc_ids.get("REL") if "REL" in chs_run else None,
                        }
                        if spath is not None:
                            patched = _patch_preassembled_stage(
                                spath, chs_run, doc_ids, sub_ids, base_by_ch
                            )
                            if patched is not None:
                                return patched
                        all_st = dp.extract_all_dialogue_stages(
                            timeline,
                            schemas=schemas_root,
                            substitutions=substitutions,
                            max_workers=concurrency.dialogue_workers,
                        )
                        return {
                            ch: dp.assemble_dialogue_stage(
                                all_st[ch],
                                substitutions=substitutions,
                                textmap_doc_ids=doc_ids[ch],
                                subtitle_doc_ids=sub_ids[ch],
                                baseline_textmap_doc_ids=base_by_ch[ch],
                            )
                            for ch in chs_run
                            if ch in all_st
                        }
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

            manifest = build_bundle_from_pipeline_result(
                text_result,
                out_dir,
                dialogue_builder=dialogue_builder,
                pack_path=pack_path,
                heap_size=heap_size,
                num_threads=num_threads,
                workers=workers,
                on_stage=(lambda s, _t, lbl: _emit(s + 3, lbl)) if on_stage is not None else None,
                on_stats=on_stats,
                schemas_dir=schemas_root,
            )
            if schemas_swap is not None:
                replace_dir(*schemas_swap)
                schemas_swap = None
            return manifest
        except BaseException:
            failed = True
            raise
        finally:
            for pool in (text_pool, dialogue_pool):
                if pool is not None:
                    pool.shutdown(wait=True, cancel_futures=failed)
            if failed and schemas_swap is not None:
                shutil.rmtree(schemas_swap[0], ignore_errors=True)
