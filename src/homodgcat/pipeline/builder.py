from __future__ import annotations

import contextlib
import gc
import multiprocessing
import shutil
import tempfile
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import msgspec

from homodgcat.bundle import manifest as mf
from homodgcat.bundle import models as bm
from homodgcat.bundle.archive import replace_dir, stage_bundle_archive
from homodgcat.config import models as cm
from homodgcat.config.loader import load_substitutions
from homodgcat.core.codec import dump_msgpack, load_msgpack, staging_path
from homodgcat.core.logging import configure_worker_logging, current_log_level
from homodgcat.core.resources import BuildConcurrency, resolve_build_concurrency
from homodgcat.core.types import Locale, TextSource
from homodgcat.core.version import format_version
from homodgcat.dialogue import pipeline as dp
from homodgcat.dialogue.assembler import patch_preassembled_dialogue_result
from homodgcat.dialogue.models import DialogueBuildResult, DialogueSnapshotSpec
from homodgcat.pipeline import sqlite_writer as sw
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.schemas.loader import load_mapping_for_version
from homodgcat.schemas.models import REL_DIALOGUE_SOURCES
from homodgcat.schemas.resolver import resolve_active_schemas
from homodgcat.sources.timeline import load_timeline
from homodgcat.text.models import TextPipelineResult
from homodgcat.text.pipeline import run_text_pipeline

type DialogueBuilderHook = Callable[
    [dict[Locale, dict[str, int]], dict[Locale, dict[str, int]]],
    DialogueBuildResult | None,
]
type StageCallback = Callable[[int, int, str], None]
type StatsCallback = Callable[[list[bm.VersionRow], bm.BundleCounts], None]

DEFAULT_ASYNC_DIALOGUE_MIN_DOCS = 10_000
_DEFAULT_TANTIVY_HEAP_SIZE = 512_000_000
_DEFAULT_TANTIVY_NUM_THREADS = 0


class _PreassembledDialoguePayload(msgspec.Struct, kw_only=True, frozen=True):
    prebuilt_result: DialogueBuildResult
    missing_keys: tuple[str, ...]


def _make_staging_dir(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = staging_path(target, "build")
    staging.mkdir(parents=True, exist_ok=False)
    return staging


def _emit(on_stage: StageCallback | None, step: int, total: int, label: str) -> None:
    if on_stage is not None:
        on_stage(step, total, label)


def _extract_dialogue_stage_worker(
    latest_spec: DialogueSnapshotSpec,
    previous_spec: DialogueSnapshotSpec | None,
    schemas_dir: str,
    substitutions: cm.SubstitutionTable,
    out_path: str,
    max_workers: int,
) -> str:
    state = dp.extract_dialogue_stage_from_specs(
        latest_spec,
        previous_spec,
        schemas=Path(schemas_dir),
        substitutions=substitutions,
        preassemble=True,
        max_workers=max_workers,
    )
    if state.prebuilt_result is None:
        raise RuntimeError("Preassembled dialogue extraction returned no prebuilt_result")
    return dump_msgpack(
        out_path,
        _PreassembledDialoguePayload(
            prebuilt_result=state.prebuilt_result, missing_keys=state.preassembled_missing_keys
        ),
    )


def _format_version_opt(code: int | None) -> str | None:
    return format_version(code) if code is not None else None


def _effective_channel(
    version_codes: Mapping[TextSource, int | None],
) -> bm.EffectiveLatestChannel:
    return bm.EffectiveLatestChannel(
        textmap=_format_version_opt(version_codes.get("TextMap")),
        readable=_format_version_opt(version_codes.get("Readable")),
        subtitle=_format_version_opt(version_codes.get("Subtitle")),
    )


def _build_bundle_from_pipeline_result(
    result: TextPipelineResult,
    out_dir: str | Path,
    *,
    dialogue: DialogueBuildResult | None = None,
    dialogue_builder: DialogueBuilderHook | None = None,
    async_dialogue_min_docs: int = DEFAULT_ASYNC_DIALOGUE_MIN_DOCS,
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
    schemas_swap: tuple[Path, Path] | None = None,
) -> bm.Manifest:
    if async_dialogue_min_docs < 0:
        raise ValueError("async_dialogue_min_docs must be non-negative")
    resolved = concurrency if concurrency is not None else resolve_build_concurrency(workers)
    should_defer = (not resolved.dialogue_overlap) if defer_dialogue is None else defer_dialogue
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
    effective_latest = bm.EffectiveLatest(
        rel=_effective_channel(result.effective_latest_rel),
        beta=(
            _effective_channel(result.effective_latest_beta)
            if result.latest_beta_code is not None
            else None
        ),
    )

    try:
        has_dialogue = dialogue is not None or dialogue_builder is not None
        _emit(
            on_stage,
            stage_offset + 1,
            total,
            "Writing SQLite and dialogue" if has_dialogue else "Writing SQLite",
        )
        if (
            not should_defer
            and dialogue is None
            and dialogue_builder is not None
            and result.latest_rel_textmap_doc_ids is not None
        ):
            dialogue = dialogue_builder(
                result.latest_rel_textmap_doc_ids,
                result.latest_rel_subtitle_doc_ids or {"CHS": {}, "EN": {}},
            )
            dialogue_builder = None
        deferred = dialogue_builder if dialogue is None else None
        single_pass = deferred is None

        conn, tmp_path = sw.open_sqlite_staging(sqlite_path)
        dialogue_pruned = False
        changelog_new_line_ids: tuple[int, ...] = ()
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
                dialogue_result=dialogue if single_pass else None,
                populate_ref_kinds=True if single_pass else None,
            )
            del result
            gc.collect()
            if deferred is not None:
                conn.execute("PRAGMA shrink_memory")
                dialogue = deferred(
                    dp.read_latest_rel_textmap_doc_ids(conn),
                    dp.read_latest_rel_subtitle_doc_ids(conn),
                )
            if dialogue is not None:
                changelog_new_line_ids = dialogue.changelog_new_line_ids
                sw.write_dialogue_tables(conn, dialogue)
                del dialogue
                gc.collect()
                if not single_pass:
                    sw.prune_dialogue_excel_overlap(conn)
                    dialogue_pruned = True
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
            changelog_new_line_ids=changelog_new_line_ids,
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
                num_threads=num_threads if num_threads > 0 else resolved.tantivy_threads,
                max_workers=resolved.tantivy_workers,
            )
            _emit(on_stage, stage_offset + 3, total, "Writing manifest and checksums")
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
                build_tantivy_indexes(
                    staging_dir,
                    sqlite_path,
                    heap_size=heap_size,
                    num_threads=num_threads if num_threads > 0 else resolved.tantivy_threads,
                    max_workers=resolved.tantivy_workers,
                )
                _emit(on_stage, stage_offset + 3, total, "Writing manifest and checksums")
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
    dialogue: DialogueBuildResult | None = None,
    dialogue_builder: DialogueBuilderHook | None = None,
    async_dialogue_min_docs: int = DEFAULT_ASYNC_DIALOGUE_MIN_DOCS,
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
        async_dialogue_min_docs=async_dialogue_min_docs,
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
    if async_dialogue_min_docs < 0:
        raise ValueError("async_dialogue_min_docs must be non-negative")
    concurrency = resolve_build_concurrency(workers)

    total = 7 if pack_path is not None else 6
    substitutions = load_substitutions(substitutions_path)
    schemas_staging: Path | None = None
    schemas_swap: tuple[Path, Path] | None = None
    dialogue_pool: ProcessPoolExecutor | None = None
    dialogue_future: Future[str] | None = None

    with contextlib.ExitStack() as stack:
        try:
            _emit(on_stage, 1, total, "Loading timeline")
            timeline = stack.enter_context(load_timeline(sources_path, registry_path=registry_path))
            if schemas_dir is None:
                _emit(on_stage, 2, total, "Resolving active schemas")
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
                resolve_active_schemas(
                    timeline, out_dir=schemas_root, max_workers=concurrency.schema_workers
                )
            else:
                _emit(on_stage, 2, total, "Loading schemas")
                schemas_root = Path(schemas_dir)

            field_mapping = load_mapping_for_version(schemas_root, timeline.latest_rel.version)
            dialogue_builder: DialogueBuilderHook | None = None
            overlap_specs: tuple[DialogueSnapshotSpec, DialogueSnapshotSpec | None] | None = None
            if any(src in field_mapping.sources for src in REL_DIALOGUE_SOURCES):
                latest_spec = dp.snapshot_to_dialogue_spec(timeline.latest_rel)
                prev_spec = (
                    dp.snapshot_to_dialogue_spec(timeline.previous_rel)
                    if timeline.previous_rel is not None
                    else None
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
                if (
                    latest_spec is not None
                    and (timeline.previous_rel is None or prev_spec is not None)
                    and want_overlap
                ):
                    overlap_specs = (latest_spec, prev_spec)

                def _build_dialogue(
                    doc_ids: dict[Locale, dict[str, int]],
                    sub_doc_ids: dict[Locale, dict[str, int]],
                ) -> DialogueBuildResult:
                    nonlocal dialogue_future, dialogue_pool
                    try:
                        if dialogue_future is not None:
                            future, pool = dialogue_future, dialogue_pool
                            dialogue_future = dialogue_pool = None
                            try:
                                stage_path = future.result()
                            finally:
                                if pool is not None:
                                    pool.shutdown(wait=True)
                            payload = load_msgpack(
                                stage_path, _PreassembledDialoguePayload, unlink=True
                            )
                            patched = patch_preassembled_dialogue_result(
                                payload.prebuilt_result,
                                missing_keys=payload.missing_keys,
                                doc_id_by_key_chs=doc_ids["CHS"],
                                doc_id_by_key_en=doc_ids["EN"],
                                subtitle_doc_id_by_key_chs=sub_doc_ids["CHS"],
                                subtitle_doc_id_by_key_en=sub_doc_ids["EN"],
                            )
                            del payload
                            if patched is not None:
                                return patched
                        return dp.run_dialogue_pipeline(
                            timeline,
                            schemas=schemas_root,
                            substitutions=substitutions,
                            doc_id_by_key_chs=doc_ids["CHS"],
                            doc_id_by_key_en=doc_ids["EN"],
                            subtitle_doc_id_by_key_chs=sub_doc_ids["CHS"],
                            subtitle_doc_id_by_key_en=sub_doc_ids["EN"],
                            max_workers=concurrency.dialogue_workers,
                        )
                    finally:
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
                    overlap_specs[0],
                    overlap_specs[1],
                    str(schemas_root.resolve()),
                    substitutions,
                    str(Path(stage_tmp) / "dialogue_stage.msgpack"),
                    concurrency.dialogue_workers,
                )

            def _run_text() -> TextPipelineResult:
                result = run_text_pipeline(
                    timeline,
                    substitutions=substitutions,
                    schemas=schemas_root,
                    max_workers=concurrency.text_workers,
                )
                if dialogue_builder is None:
                    timeline.close()
                return result

            manifest = _build_bundle_from_pipeline_result(
                _run_text(),
                out_dir,
                dialogue_builder=dialogue_builder,
                async_dialogue_min_docs=async_dialogue_min_docs,
                pack_path=pack_path,
                heap_size=heap_size,
                num_threads=num_threads,
                concurrency=concurrency,
                defer_dialogue=overlap_specs is None and not concurrency.dialogue_overlap,
                on_stage=on_stage,
                on_stats=on_stats,
                stage_offset=3,
                stage_total=total,
                schemas_swap=schemas_swap,
            )
            schemas_staging = None
            return manifest
        except BaseException:
            if dialogue_pool is not None:
                dialogue_pool.shutdown(wait=True, cancel_futures=True)
                dialogue_pool = None
            if schemas_staging is not None:
                shutil.rmtree(schemas_staging, ignore_errors=True)
            raise
        finally:
            if dialogue_pool is not None:
                dialogue_pool.shutdown(wait=True)
