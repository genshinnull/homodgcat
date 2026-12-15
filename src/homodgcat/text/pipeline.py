from __future__ import annotations

import contextlib
import gc
import tempfile
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import override

import msgspec

from homodgcat.bundle import models as bundle_models
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.codec import dump_msgpack, load_msgpack
from homodgcat.core.logging import spawn_executor
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS, LOCALES, Channel, Locale, TextSource
from homodgcat.core.version import Version
from homodgcat.schemas import models as schema_models
from homodgcat.schemas.loader import resolve_field_mapping
from homodgcat.sources import timeline as sources_timeline
from homodgcat.sources.base import SnapshotReader
from homodgcat.text import aggregator as text_aggregator
from homodgcat.text import excel as text_excel
from homodgcat.text import extractors as text_extractors
from homodgcat.text import metadata as text_metadata
from homodgcat.text.changelog import build_changelogs
from homodgcat.text.models import TextPipelineResult
from homodgcat.text.normalize import normalize_raw_textmap

_MAX_CHUNKS_PER_LOCALE = 6
_EXCEL_PATHS: tuple[str, ...] = ("ExcelBinOutput",)
_BOOT_PATHS: tuple[str, ...] = ("TextMap", "ExcelBinOutput")
type _ExcelSnapshotMap = dict[str, text_excel.ExcelSnapshotFileData]


@dataclass(frozen=True, slots=True)
class _SnapshotTask:
    primary: sources_timeline.SnapshotReaderSpec
    readable: sources_timeline.SnapshotReaderSpec | None
    readable_is_supplementary: bool
    include_subtitle: bool
    locale: Locale


class _DiffDeltaContext(msgspec.Struct):
    channel: Channel
    old_spec: sources_timeline.SnapshotReaderSpec
    new_spec: sources_timeline.SnapshotReaderSpec
    base_paths: tuple[str, str]
    old_overrides: dict[Locale, dict[str, str]]
    new_overrides: dict[Locale, dict[str, str]]
    old_valid_hashes: list[int]
    new_valid_hashes: list[int]
    changed_keys: dict[Locale, list[str]]


class _ListDocTextMapping(Mapping[int, str]):
    __slots__ = ("_texts",)

    def __init__(self, texts: list[str]) -> None:
        self._texts = texts

    @override
    def __getitem__(self, key: int) -> str:
        if 1 <= key < len(self._texts):
            return self._texts[key]
        raise KeyError(key)

    @override
    def __iter__(self) -> Iterator[int]:
        return iter(range(1, len(self._texts)))

    @override
    def __len__(self) -> int:
        return max(0, len(self._texts) - 1)


class _DeltaTextMap(Mapping[str, str]):
    __slots__ = ("_base", "_overrides")

    def __init__(self, base: Mapping[str, str], overrides: Mapping[str, str]) -> None:
        self._base, self._overrides = base, overrides

    @override
    def __getitem__(self, key: str) -> str:
        if (val := self._overrides.get(key)) is not None:
            if val:
                return val
            raise KeyError(key)
        return self._base[key]

    @override
    def __iter__(self) -> Iterator[str]:
        yield from (key for key in self._base if (val := self._overrides.get(key)) is None or val)
        yield from (key for key, val in self._overrides.items() if val and key not in self._base)

    @override
    def __len__(self) -> int:
        return len(self._base) + sum(
            (1 if val and key not in self._base else -1 if not val and key in self._base else 0)
            for key, val in self._overrides.items()
        )


type _ChunkItem = tuple[int, Version, int, _SnapshotTask]
type _StreamEntry = tuple[int, Version, int, SnapshotReader, SnapshotReader | None, bool, bool]
type _BootResult = tuple[dict[str, str], dict[str, str], list[tuple[str, str]], bool]
type _ChunkResult = tuple[str, list[bundle_models.VersionRow]]
type _LocaleDelta = tuple[set[str], dict[str, str], dict[str, str]]
type _DiffExtra = tuple[set[int], set[int], dict[Locale, set[str]], list[str]] | None
type _SerialDiff = tuple[
    Channel, SnapshotReader, SnapshotReader, int, int, _ExcelSnapshotMap, _DiffExtra
]
type _AnyFuture = Future[None] | Future[_BootResult] | Future[_ChunkResult] | Future[str]
type _StageOutput = tuple[
    text_aggregator.AggregatedTextData,
    text_aggregator.AggregatedTextData,
    _ExcelSnapshotMap,
    _ExcelSnapshotMap | None,
    dict[str, int],
    list[bundle_models.ReadableTitleRow],
    list[str],
]


@contextlib.contextmanager
def _suspend_gc() -> Generator[None]:
    if was_enabled := gc.isenabled():
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _noop_warmup() -> None:
    return None


def _has_own_readable(snapshot: sources_timeline.Snapshot) -> bool:
    return not (snapshot.version.channel == "BETA" and snapshot.readable_version.channel != "BETA")


def _has_own_subtitle(snapshot: sources_timeline.Snapshot) -> bool:
    return not snapshot.subtitle_carried_over


def _snapshot_to_task(snapshot: sources_timeline.Snapshot, locale: Locale) -> _SnapshotTask | None:
    has_readable = _has_own_readable(snapshot)
    include_subtitle = _has_own_subtitle(snapshot)
    is_official = has_readable and not snapshot.readable_is_supplementary
    primary_path_list = ["TextMap"]
    if is_official:
        primary_path_list.append(f"Readable/{locale}")
    if include_subtitle:
        primary_path_list.append(f"Subtitle/{locale}")
    primary_paths = tuple(primary_path_list)
    if (
        primary_spec := sources_timeline.reader_to_spec(snapshot.primary_reader, primary_paths)
    ) is None:
        return None
    readable_spec: sources_timeline.SnapshotReaderSpec | None = None
    if (
        has_readable
        and (
            readable_spec := sources_timeline.reader_to_spec(
                snapshot.readable_reader,
                primary_paths if is_official else (locale, f"Readable/{locale}"),
            )
        )
        is None
    ):
        return None
    return _SnapshotTask(
        primary_spec,
        readable_spec,
        snapshot.readable_is_supplementary,
        include_subtitle,
        locale,
    )


def _partition_weighted[T](
    items: Sequence[T], requested_chunks: int, group_keys: Sequence[str]
) -> list[list[T]]:
    total = len(items)
    chunk_count = max(1, min(requested_chunks, total))
    if chunk_count <= 1:
        return [list(items)] if total else []
    weights = [1.0 + 6.0 * ((idx / (total - 1)) ** 3.5) for idx in range(total)]
    partitions: list[list[T]] = []
    start, remaining = 0, sum(weights)
    for chunk_idx in range(chunk_count):
        if (chunks_left := chunk_count - chunk_idx) == 1:
            partitions.append(list(items[start:]))
            break
        target = remaining / chunks_left
        acc, end, max_end = 0.0, start, total - chunks_left + 1
        while end < max_end:
            switched_group = end > start and group_keys[end] != group_keys[end - 1]
            if (
                switched_group
                and acc >= target * 0.55
                and (remaining - acc) <= target * (chunks_left - 1) * 1.2
            ):
                break
            limit = target * (
                1.35 if end + 1 < max_end and group_keys[end + 1] != group_keys[end] else 1.0
            )
            if end > start and acc + weights[end] > limit and acc >= target * 0.7:
                break
            acc += weights[end]
            end += 1
        partitions.append(list(items[start:end]))
        remaining -= acc
        start = end
    return partitions


def _submit_order(count: int) -> list[int]:
    if count <= 2:
        return list(range(count))
    mid = count // 2
    return [mid, 0, *(idx for idx in range(count - 1, 0, -1) if idx != mid)]


def _derive_valid_hashes(
    base_hashes: set[int],
    overrides: Mapping[Locale, Mapping[str, str]],
    target_docs: Mapping[Locale, Mapping[str, int]],
) -> set[int]:
    chs_overrides, en_overrides = overrides["CHS"], overrides["EN"]
    if not chs_overrides and not en_overrides:
        return base_hashes
    chs_target, en_target = target_docs["CHS"], target_docs["EN"]
    added = [key for key, val in chs_overrides.items() if val] + [
        key for key, val in en_overrides.items() if val
    ]
    removed = [key for key, val in chs_overrides.items() if not val and key not in en_target]
    removed.extend(key for key, val in en_overrides.items() if not val and key not in chs_target)
    if not added and not removed:
        return base_hashes
    derived = set(base_hashes)
    if removed:
        derived.difference_update(text_excel.build_valid_hash_ints(removed))
    if added:
        derived.update(text_excel.build_valid_hash_ints(added))
    return derived


def _locale_deltas(
    base: Mapping[str, int],
    old: Mapping[str, int],
    new: Mapping[str, int],
    texts: list[str],
) -> _LocaleDelta:
    base_get = base.get

    def _vs_base(other: Mapping[str, int]) -> dict[str, str]:
        overrides = {
            key: texts[doc_id]
            for key, doc_id in other.items()
            if (base_doc := base_get(key)) != doc_id
            and (base_doc is None or texts[base_doc] != texts[doc_id])
        }
        overrides.update(dict.fromkeys(base.keys() - other.keys(), ""))
        return overrides

    if new is base or old is base:
        overrides = _vs_base(old if new is base else new)
        return (set(overrides), overrides, {}) if new is base else (set(overrides), {}, overrides)
    old_overrides = _vs_base(old)
    old_get = old.get
    changed: set[str] = set()
    new_overrides = dict(old_overrides)
    for key, new_doc in new.items():
        if (old_doc := old_get(key)) != new_doc and (
            old_doc is None or texts[old_doc] != texts[new_doc]
        ):
            new_text = texts[new_doc]
            changed.add(key)
            if (base_doc := base_get(key)) is not None and texts[base_doc] == new_text:
                new_overrides.pop(key, None)
            else:
                new_overrides[key] = new_text
    for key in old.keys() - new.keys():
        changed.add(key)
        if key in base:
            new_overrides[key] = ""
        else:
            new_overrides.pop(key, None)
    return changed, old_overrides, new_overrides


def _strip_refs(
    snap: text_excel.ExcelSnapshotFileData, changed: set[str]
) -> text_excel.ExcelSnapshotFileData:
    if not snap.ref_positions:
        return snap
    ref_keys = snap.ref_positions.keys()
    return msgspec.structs.replace(
        snap,
        ref_positions={}
        if ref_keys.isdisjoint(changed)
        else dict.fromkeys(ref_keys & changed, (1, 1)),
    )


def _stream_into_aggregator(
    entries: Iterable[_StreamEntry],
    locale: Locale,
    manual_textmap: Mapping[str, str],
    substitutions: SubstitutionTable,
    capture_codes: set[int],
) -> text_aggregator.TextAggregator:
    aggregator = text_aggregator.TextAggregator(
        capture_version_codes=capture_codes, locales=(locale,)
    )
    readable_official_cache: dict[str, str] = {}
    readable_supp_cache: dict[str, str] = {}
    subtitle_cache: dict[str, str] = {}
    prev_textmap_cache: text_aggregator.SourceDeltaCache | None = None

    def _normalize_batch(
        raw_map: Mapping[str, str],
    ) -> tuple[list[tuple[str, str]], dict[str, str]]:
        return normalize_raw_textmap(
            raw_map,
            locale=locale,
            manual_textmap=manual_textmap,
            substitutions=substitutions,
            strict_realnames=True,
        )

    for (
        bit_idx,
        version,
        seq_idx,
        primary_reader,
        readable_reader,
        is_supplementary,
        include_subtitle,
    ) in entries:
        version_label = version.label
        raw_textmap = text_extractors.extract_textmap(
            primary_reader, locale, version_label=version_label
        )
        raw_readable: dict[str, str] = {}
        if readable_reader is not None:
            extract_fn = (
                text_extractors.extract_readable_supplementary
                if is_supplementary
                else text_extractors.extract_readable_official
            )
            raw_readable = extract_fn(
                readable_reader,
                locale,
                version_label=version_label,
                blob_cache=readable_supp_cache if is_supplementary else readable_official_cache,
            )
        raw_subtitle = (
            text_extractors.extract_subtitle(
                primary_reader, locale, version_label=version_label, blob_cache=subtitle_cache
            )
            if include_subtitle
            else {}
        )
        prev_textmap_cache = aggregator.add_locale_snapshot_with_raw_textmap(
            version=version,
            seq_idx=seq_idx,
            bit_idx=bit_idx,
            locale=locale,
            raw_textmap=raw_textmap,
            prev_textmap_cache=prev_textmap_cache,
            normalize_textmap=_normalize_batch,
            raw_readable=raw_readable,
            raw_subtitle=raw_subtitle,
        )
        del raw_textmap, raw_readable, raw_subtitle
    return aggregator


def _run_boot_task(
    spec: sources_timeline.SnapshotReaderSpec,
    locale: Locale,
    version_label: str,
    field_mapping: schema_models.FieldMapping,
    valid_hashes_out: str,
    want_excel_files: bool,
) -> _BootResult:
    with sources_timeline.git_sessions() as sessions:
        reader = sources_timeline.open_reader_from_spec(spec, sessions)
        raw_textmap = text_extractors.extract_textmap(reader, locale, version_label=version_label)
        manual_map = text_metadata.extract_manual_textmap_for_snapshot(
            reader, field_mapping, {locale: raw_textmap}
        )[locale]
        if has_hashes := bool(valid_hashes := text_excel.build_valid_hash_ints(raw_textmap.keys())):
            dump_msgpack(valid_hashes_out, list(valid_hashes))
        title_keys = text_metadata.collect_readable_title_hash_keys(reader, field_mapping)
        excel_files = text_excel.list_eligible_excel_files(reader) if want_excel_files else []
        return (
            manual_map,
            {key: raw_textmap[key] for key in title_keys if key in raw_textmap},
            excel_files,
            has_hashes,
        )


def _run_chunk_worker(
    items: list[_ChunkItem],
    locale: Locale,
    manual_textmap: Mapping[str, str],
    substitutions: SubstitutionTable,
    out_path: str,
) -> _ChunkResult:
    with sources_timeline.git_sessions() as sessions, _suspend_gc():

        def _iter_entries() -> Iterator[_StreamEntry]:
            for bit_idx, version, seq_idx, task in items:
                primary_reader = sources_timeline.open_reader_from_spec(task.primary, sessions)
                readable_reader = (
                    None
                    if task.readable is None
                    else primary_reader
                    if task.readable == task.primary
                    else sources_timeline.open_reader_from_spec(task.readable, sessions)
                )
                yield (
                    bit_idx,
                    version,
                    seq_idx,
                    primary_reader,
                    readable_reader,
                    task.readable_is_supplementary,
                    task.include_subtitle,
                )

        aggregator = _stream_into_aggregator(
            _iter_entries(), locale, manual_textmap, substitutions, set()
        )
        versions, chunk = aggregator.version_presence(), aggregator.export_chunk(locale)
        del aggregator
        dump_msgpack(out_path, chunk)
        del chunk
        return out_path, versions


def _run_merge_worker(paths: list[str], locale: Locale, out_path: str) -> str:
    with _suspend_gc():
        aggregator = text_aggregator.TextAggregator(locales=(locale,))
        for path in paths:
            chunk = load_msgpack(path, text_aggregator.ChunkAggregationData, unlink=True)
            aggregator.merge_chunk(chunk)
            del chunk
        merged_chunk = aggregator.export_chunk(locale)
        del aggregator
        dump_msgpack(out_path, merged_chunk)
        del merged_chunk
    return out_path


def _run_excel_snapshot_task(
    spec: sources_timeline.SnapshotReaderSpec,
    valid_hashes_path: str,
    subset: list[tuple[str, str]],
    out_path: str,
) -> str:
    with sources_timeline.git_sessions() as sessions, _suspend_gc():
        valid_hashes = set(load_msgpack(valid_hashes_path, list[int]))
        reader = sources_timeline.open_reader_from_spec(spec, sessions)
        return dump_msgpack(
            out_path,
            text_excel.extract_excel_snapshot_data(
                reader, (), valid_text_hashes=valid_hashes, eligible_subset=subset
            ),
        )


def _run_excel_first_seen_task(
    items: list[tuple[int, sources_timeline.SnapshotReaderSpec]], out_path: str
) -> str:
    with sources_timeline.git_sessions() as sessions:
        snapshots = [
            (version_code, sources_timeline.open_reader_from_spec(spec, sessions))
            for version_code, spec in items
        ]
        return dump_msgpack(out_path, text_excel.collect_excel_first_seen_codes(snapshots))


def _run_excel_diff_task(ctx_path: str, snap_path: str, subset: list[str], out_path: str) -> str:
    with sources_timeline.git_sessions() as sessions, _suspend_gc():
        ctx = load_msgpack(ctx_path, _DiffDeltaContext)
        base_textmaps: dict[Locale, dict[str, str]] = {
            "CHS": load_msgpack(ctx.base_paths[0], dict[str, str]),
            "EN": load_msgpack(ctx.base_paths[1], dict[str, str]),
        }
        snap = load_msgpack(snap_path, dict[str, text_excel.ExcelSnapshotFileData])
        old_reader = sources_timeline.open_reader_from_spec(ctx.old_spec, sessions)
        new_reader = (
            old_reader
            if ctx.new_spec == ctx.old_spec
            else sources_timeline.open_reader_from_spec(ctx.new_spec, sessions)
        )

        def _apply_overrides(
            overrides: Mapping[Locale, dict[str, str]],
        ) -> dict[Locale, Mapping[str, str]]:
            return {
                loc: _DeltaTextMap(base_textmaps[loc], delta)
                if (delta := overrides[loc])
                else base_textmaps[loc]
                for loc in LOCALES
            }

        rows = text_excel.build_excel_channel_diffs(
            channel=ctx.channel,
            old_reader=old_reader,
            new_reader=new_reader,
            old_textmaps=_apply_overrides(ctx.old_overrides),
            new_textmaps=_apply_overrides(ctx.new_overrides),
            new_filenames=set(snap),
            new_snapshot_data=snap,
            old_valid_text_hashes=set(ctx.old_valid_hashes),
            new_valid_text_hashes=set(ctx.new_valid_hashes),
            changed_textmap_keys={loc: set(keys) for loc, keys in ctx.changed_keys.items()},
            filenames_subset=subset,
        )
        return dump_msgpack(out_path, rows)


def _snapshot_textmaps(
    captured: Mapping[int, Mapping[tuple[Locale, TextSource], Mapping[str, int]]],
    version_code: int,
    texts: list[str],
) -> dict[Locale, dict[str, str]]:
    snap, text_count = captured.get(version_code, {}), len(texts)
    return {
        loc: {
            key: texts[doc_id]
            for key, doc_id in snap.get((loc, "TextMap"), {}).items()
            if 1 <= doc_id < text_count
        }
        for loc in LOCALES
    }


def _merge_versions(
    chs_versions: Sequence[bundle_models.VersionRow],
    en_versions: Sequence[bundle_models.VersionRow],
) -> list[bundle_models.VersionRow]:
    return [
        bundle_models.VersionRow(
            code=chs_ver.code,
            label=chs_ver.label,
            channel=chs_ver.channel,
            seq_idx=chs_ver.seq_idx,
            has_textmap=chs_ver.has_textmap or en_ver.has_textmap,
            has_readable=chs_ver.has_readable or en_ver.has_readable,
            has_subtitle=chs_ver.has_subtitle or en_ver.has_subtitle,
        )
        for chs_ver, en_ver in zip(chs_versions, en_versions, strict=True)
    ]


def _diff_specs_for(
    timeline: sources_timeline.SnapshotTimeline,
    chs_data: text_aggregator.AggregatedTextData,
    rel_excel: _ExcelSnapshotMap,
    beta_excel: _ExcelSnapshotMap | None,
) -> list[tuple[Channel, SnapshotReader, SnapshotReader, int, int, _ExcelSnapshotMap]]:
    return [
        (channel, old_snap.primary_reader, new_snap.primary_reader, old_code, new_code, snap_data)
        for channel, old_snap, new_snap, old_code, new_code, snap_data in zip(
            CHANNELS,
            (timeline.previous_rel, timeline.previous_beta_base),
            (timeline.latest_rel, timeline.latest_beta),
            (chs_data.previous_rel_code, chs_data.previous_beta_base_code),
            (chs_data.latest_rel_code, chs_data.latest_beta_code),
            (rel_excel, beta_excel),
            strict=True,
        )
        if old_snap
        and new_snap
        and old_code is not None
        and new_code is not None
        and snap_data is not None
    ]


def _run_parallel(
    executor: ProcessPoolExecutor,
    tmp_dir: Path,
    workers: int,
    timeline: sources_timeline.SnapshotTimeline,
    tasks: Mapping[Locale, list[_SnapshotTask]],
    rel_map: schema_models.FieldMapping,
    beta_map: schema_models.FieldMapping | None,
    substitutions: SubstitutionTable,
    capture_codes: set[int],
    diff_futures: dict[Channel, list[Future[str]]],
    all_futures: list[_AnyFuture],
    serial_specs: list[_SerialDiff],
) -> _StageOutput:
    snapshots, latest_rel, latest_beta = (
        timeline.snapshots,
        timeline.latest_rel,
        timeline.latest_beta,
    )
    locale_workers: dict[Locale, int] = {
        "CHS": min(_MAX_CHUNKS_PER_LOCALE, max(1, workers // 2)),
        "EN": min(_MAX_CHUNKS_PER_LOCALE, max(1, workers - workers // 2)),
    }
    group_keys = [task.primary.path for task in tasks["CHS"]]
    chunks_by_locale = {
        loc: _partition_weighted(
            [
                (idx, snap.version, snap.seq_idx, task)
                for idx, (snap, task) in enumerate(zip(snapshots, tasks[loc], strict=True))
            ],
            min(locale_workers[loc], max(1, len(snapshots) // 2)) if locale_workers[loc] > 1 else 1,
            group_keys,
        )
        for loc in LOCALES
    }
    rel_excel_spec = sources_timeline.reader_to_spec(latest_rel.primary_reader, _EXCEL_PATHS)
    beta_excel_spec = (
        sources_timeline.reader_to_spec(latest_beta.primary_reader, _EXCEL_PATHS)
        if latest_beta
        else None
    )
    rel_boot_spec = sources_timeline.reader_to_spec(latest_rel.primary_reader, _BOOT_PATHS)
    beta_boot_spec = (
        sources_timeline.reader_to_spec(latest_beta.primary_reader, _BOOT_PATHS)
        if latest_beta and beta_map
        else None
    )
    assert rel_boot_spec is not None and rel_excel_spec is not None

    rel_en_vh_path = str(tmp_dir / "vh_re.mp")
    beta_chs_vh_path = str(tmp_dir / "vh_bc.mp")
    beta_en_vh_path = str(tmp_dir / "vh_be.mp")
    rel_en_future = executor.submit(
        _run_boot_task,
        rel_boot_spec,
        "EN",
        latest_rel.version.label,
        rel_map,
        rel_en_vh_path,
        False,
    )
    all_futures.append(rel_en_future)
    beta_chs_future = beta_en_future = None
    if latest_beta and beta_map and beta_boot_spec:
        beta_chs_future = executor.submit(
            _run_boot_task,
            beta_boot_spec,
            "CHS",
            latest_beta.version.label,
            beta_map,
            beta_chs_vh_path,
            True,
        )
        beta_en_future = executor.submit(
            _run_boot_task,
            beta_boot_spec,
            "EN",
            latest_beta.version.label,
            beta_map,
            beta_en_vh_path,
            False,
        )
        all_futures.extend((beta_chs_future, beta_en_future))
    all_futures.extend(
        executor.submit(_noop_warmup) for _ in range(max(0, workers - len(all_futures)))
    )

    rel_reader = sources_timeline.narrow_reader(latest_rel.primary_reader, _BOOT_PATHS)
    rel_raw_chs = text_extractors.extract_textmap(
        rel_reader, "CHS", version_label=latest_rel.version.label
    )
    rel_manual_chs = text_metadata.extract_manual_textmap_for_snapshot(
        rel_reader, rel_map, {"CHS": rel_raw_chs}
    )["CHS"]
    rel_valid_hashes = text_excel.build_valid_hash_ints(rel_raw_chs.keys())
    rel_eligible = text_excel.list_eligible_excel_files(rel_reader)
    rel_manual_en, rel_title_en, _, rel_en_has_hashes = rel_en_future.result()
    rel_manual: dict[Locale, dict[str, str]] = {"CHS": rel_manual_chs, "EN": rel_manual_en}
    rel_title_textmaps: dict[Locale, dict[str, str]] = {"CHS": rel_raw_chs, "EN": rel_title_en}
    beta_manual: dict[Locale, dict[str, str]] | None = None
    beta_title_textmaps: dict[Locale, dict[str, str]] | None = None
    beta_eligible: list[tuple[str, str]] = []
    beta_chs_has_hashes = beta_en_has_hashes = beta_has_hashes = False
    if beta_chs_future and beta_en_future:
        beta_man_chs, beta_title_chs, beta_eligible, beta_chs_has_hashes = beta_chs_future.result()
        beta_man_en, beta_title_en, _, beta_en_has_hashes = beta_en_future.result()
        beta_manual = {"CHS": beta_man_chs, "EN": beta_man_en}
        beta_title_textmaps = {"CHS": beta_title_chs, "EN": beta_title_en}
    merged_manual = text_metadata.merge_manual_textmaps(rel_manual, beta_manual)

    chunk_meta: dict[Future[_ChunkResult], tuple[Locale, int]] = {}
    chs_chunks, en_chunks = chunks_by_locale["CHS"], chunks_by_locale["EN"]
    chs_order, en_order = _submit_order(len(chs_chunks)), _submit_order(len(en_chunks))
    for pos in range(max(len(chs_order), len(en_order))):
        for loc, order, chunks in (("CHS", chs_order, chs_chunks), ("EN", en_order, en_chunks)):
            if pos < len(order):
                idx = order[pos]
                out_path = str(tmp_dir / f"{loc}_{idx}.mp")
                fut = executor.submit(
                    _run_chunk_worker, chunks[idx], loc, merged_manual[loc], substitutions, out_path
                )
                chunk_meta[fut] = (loc, idx)
                all_futures.append(fut)

    if rel_en_has_hashes:
        rel_valid_hashes.update(load_msgpack(rel_en_vh_path, list[int], unlink=True))
    rel_vh_path, beta_vh_path = str(tmp_dir / "rel_vh.mp"), str(tmp_dir / "beta_vh.mp")
    if rel_has_hashes := bool(rel_valid_hashes):
        dump_msgpack(rel_vh_path, list(rel_valid_hashes))
    del rel_valid_hashes
    if beta_chs_future and beta_en_future:
        beta_valid_hashes = {
            hash_int
            for has_flag, path in (
                (beta_chs_has_hashes, beta_chs_vh_path),
                (beta_en_has_hashes, beta_en_vh_path),
            )
            if has_flag
            for hash_int in load_msgpack(path, list[int], unlink=True)
        }
        if beta_has_hashes := bool(beta_valid_hashes):
            dump_msgpack(beta_vh_path, list(beta_valid_hashes))
        del beta_valid_hashes

    str_meta: dict[Future[str], str] = {}
    excel_shards = min(2, max(1, workers // 4))
    rel_excel: _ExcelSnapshotMap = {}
    beta_excel: _ExcelSnapshotMap | None = {} if latest_beta else None
    excel_first_seen: dict[str, int] = {}
    first_seen_items = [
        (snap.version.code, spec)
        for snap in snapshots
        if (spec := sources_timeline.reader_to_spec(snap.primary_reader, _EXCEL_PATHS)) is not None
    ]
    if first_seen_items:
        fs_fut = executor.submit(
            _run_excel_first_seen_task, first_seen_items, str(tmp_dir / "ex_fs.mp")
        )
        str_meta[fs_fut] = "EX_FS"
        all_futures.append(fs_fut)
    for tag, spec, has_vh, vh_path, eligible in (
        ("REL_EX", rel_excel_spec, rel_has_hashes, rel_vh_path, rel_eligible),
        ("BETA_EX", beta_excel_spec, beta_has_hashes, beta_vh_path, beta_eligible),
    ):
        if spec and has_vh and eligible:
            shard_count = min(excel_shards, len(eligible))
            for shard_idx in range(shard_count):
                out_path = str(tmp_dir / f"{tag}_{shard_idx}.mp")
                fut = executor.submit(
                    _run_excel_snapshot_task,
                    spec,
                    vh_path,
                    eligible[shard_idx::shard_count],
                    out_path,
                )
                str_meta[fut] = tag
                all_futures.append(fut)

    def _extract_titles(
        reader: SnapshotReader,
        field_mapping: schema_models.FieldMapping,
        textmaps: Mapping[Locale, Mapping[str, str]],
    ) -> dict[tuple[str, Locale], tuple[str, str]]:
        return text_metadata.extract_readable_titles_for_snapshot(
            reader,
            field_mapping,
            textmaps,
            manual_textmaps=merged_manual,
            substitutions=substitutions,
        )

    rel_titles = _extract_titles(rel_reader, rel_map, rel_title_textmaps)
    del rel_title_textmaps, rel_raw_chs
    beta_titles = (
        _extract_titles(
            sources_timeline.narrow_reader(latest_beta.primary_reader, _EXCEL_PATHS),
            beta_map,
            beta_title_textmaps,
        )
        if latest_beta and beta_map and beta_title_textmaps is not None
        else None
    )
    del beta_title_textmaps
    readable_titles = text_metadata.merge_readable_titles(rel_titles, beta_titles)

    with _suspend_gc():
        chs_agg = text_aggregator.TextAggregator(
            capture_version_codes=capture_codes, locales=("CHS",)
        )
        chs_ready: dict[int, str] = {}
        chs_next, en_chunk_count = 0, len(en_chunks)
        en_ready: dict[int, str] = {}
        en_versions: dict[int, list[bundle_models.VersionRow]] = {}
        sub_groups = (
            [[0, 1, 2], [4, 5]]
            if en_chunk_count == 6
            else ([list(range(en_chunk_count - 2))] if en_chunk_count >= 4 else [])
        )
        remaining_en = [
            idx
            for idx in range(en_chunk_count)
            if idx not in {j for grp in sub_groups for j in grp}
        ]
        sub_futures: dict[int, Future[str]] = {}
        sub_done: dict[int, str] = {}
        en_final_future: Future[str] | None = None
        en_final_path: str | None = None
        pending: set[Future[_ChunkResult] | Future[str]] = {*chunk_meta, *str_meta}

        def _drain_chs() -> None:
            nonlocal chs_next
            chunk_data = load_msgpack(
                chs_ready.pop(chs_next), text_aggregator.ChunkAggregationData, unlink=True
            )
            chs_agg.merge_chunk(chunk_data)
            del chunk_data
            chs_next += 1

        while pending:
            waiting_for_final = (
                en_final_future is None
                and en_final_path is None
                and len(sub_groups) == 2
                and len(sub_futures) == 2
                and len(sub_done) < 2
                and all(idx in en_ready for idx in remaining_en)
            )
            timeout = 0.0 if (chs_next in chs_ready and not waiting_for_final) else None
            for fut in wait(pending, timeout=timeout, return_when=FIRST_COMPLETED).done:
                pending.discard(fut)
                if fut in chunk_meta:
                    loc, idx = chunk_meta[fut]
                    out_path, chunk_versions = fut.result()
                    if loc == "CHS":
                        chs_ready[idx] = out_path
                    else:
                        en_ready[idx], en_versions[idx] = out_path, chunk_versions
                else:
                    tag, out_path = str_meta[fut], fut.result()
                    if tag == "REL_EX":
                        rel_excel.update(
                            load_msgpack(
                                out_path, dict[str, text_excel.ExcelSnapshotFileData], unlink=True
                            )
                        )
                    elif tag == "BETA_EX":
                        assert beta_excel is not None
                        beta_excel.update(
                            load_msgpack(
                                out_path, dict[str, text_excel.ExcelSnapshotFileData], unlink=True
                            )
                        )
                    elif tag == "EX_FS":
                        excel_first_seen = load_msgpack(out_path, dict[str, int], unlink=True)
                    else:
                        sub_done[int(tag)] = out_path
            for grp_idx, grp in enumerate(sub_groups):
                if grp_idx not in sub_futures and all(idx in en_ready for idx in grp):
                    grp_paths = [en_ready[idx] for idx in grp]
                    merge_fut = executor.submit(
                        _run_merge_worker, grp_paths, "EN", str(tmp_dir / f"en_g{grp_idx}.mp")
                    )
                    sub_futures[grp_idx], str_meta[merge_fut] = merge_fut, str(grp_idx)
                    pending.add(merge_fut)
                    all_futures.append(merge_fut)
            no_final = en_final_future is None and en_final_path is None
            if (
                no_final
                and len(sub_done) == len(sub_groups)
                and all(idx in en_ready for idx in remaining_en)
            ):
                if en_chunk_count == 1:
                    en_final_path = en_ready[0]
                else:
                    rest = [
                        *(en_ready[idx] for idx in remaining_en),
                        *(sub_done[idx] for idx in range(1, len(sub_groups))),
                    ]
                    final_inputs = (
                        [sub_done[0], *rest]
                        if sub_groups
                        else [en_ready[idx] for idx in range(en_chunk_count)]
                    )
                    en_final_future = executor.submit(
                        _run_merge_worker, final_inputs, "EN", str(tmp_dir / "en_all.mp")
                    )
                    all_futures.append(en_final_future)
            if chs_next in chs_ready and not waiting_for_final:
                _drain_chs()
        while chs_next in chs_ready:
            _drain_chs()

        flat_en_versions = [ver for idx in range(en_chunk_count) for ver in en_versions[idx]]
        merged_versions = _merge_versions(chs_agg.version_presence(), flat_en_versions)
        chs_distinct_count = chs_agg.distinct_count
        chs_data = chs_agg.finalize(merged_versions=merged_versions, doc_id_offset=0)
        texts = ["", *(dt.text for dt in chs_data.distinct_texts)]
        chs_captured, base_code = chs_data.captured_snapshots, chs_data.latest_rel_code
        base_chs_path, base_en_path = str(tmp_dir / "base_chs.mp"), str(tmp_dir / "base_en.mp")
        chs_base_vh: set[int] = set()
        chs_deltas: dict[Channel, _LocaleDelta] = {}
        if base_code is not None and base_code in chs_captured:
            chs_base_docs = chs_captured[base_code].get(("CHS", "TextMap"), {})
            dump_msgpack(
                base_chs_path, {key: texts[doc_id] for key, doc_id in chs_base_docs.items()}
            )
            chs_base_vh = text_excel.build_valid_hash_ints(chs_base_docs.keys())
            for channel, old_code, new_code in (
                ("REL", chs_data.previous_rel_code, chs_data.latest_rel_code),
                ("BETA", chs_data.previous_beta_base_code, chs_data.latest_beta_code),
            ):
                if old_code is not None and new_code is not None:
                    old_docs = chs_captured.get(old_code, {}).get(("CHS", "TextMap"), {})
                    new_docs = (
                        chs_base_docs
                        if new_code == base_code
                        else chs_captured.get(new_code, {}).get(("CHS", "TextMap"), {})
                    )
                    chs_deltas[channel] = _locale_deltas(chs_base_docs, old_docs, new_docs, texts)

        if en_final_future is not None:
            en_final_path = en_final_future.result()
        assert en_final_path is not None
        en_merged = load_msgpack(en_final_path, text_aggregator.ChunkAggregationData, unlink=True)
        texts.extend(en_merged.distinct_texts)
        en_textmaps = text_aggregator.extract_chunk_textmaps(
            en_merged, merged_versions, capture_codes, chs_distinct_count
        )
        diff_shards = min(4, max(1, workers // 2))

        def _locale_docs(ver_code: int) -> dict[Locale, dict[str, int]]:
            return {
                "CHS": chs_captured.get(ver_code, {}).get(("CHS", "TextMap"), {}),
                "EN": en_textmaps.get(ver_code, {}),
            }

        base_docs = _locale_docs(base_code) if base_code is not None else None
        diff_specs = _diff_specs_for(timeline, chs_data, rel_excel, beta_excel)
        base_valid_hashes: set[int] | None = None
        if base_docs is not None and diff_specs:
            base_valid_hashes = set(chs_base_vh)
            if en_only := base_docs["EN"].keys() - base_docs["CHS"].keys():
                base_valid_hashes.update(text_excel.build_valid_hash_ints(en_only))
            if not Path(base_chs_path).exists():
                dump_msgpack(
                    base_chs_path, {key: texts[doc_id] for key, doc_id in base_docs["CHS"].items()}
                )
            dump_msgpack(
                base_en_path, {key: texts[doc_id] for key, doc_id in base_docs["EN"].items()}
            )
        for channel, old_src_reader, new_src_reader, old_code, new_code, snap_data in diff_specs:
            old_reader = sources_timeline.narrow_reader(old_src_reader, _EXCEL_PATHS)
            new_reader = sources_timeline.narrow_reader(new_src_reader, _EXCEL_PATHS)
            if base_docs is None or base_valid_hashes is None:
                serial_specs.append(
                    (channel, old_reader, new_reader, old_code, new_code, snap_data, None)
                )
                continue
            old_docs = _locale_docs(old_code)
            new_docs = base_docs if new_code == base_code else _locale_docs(new_code)
            chs_delta = (
                chs_deltas[channel]
                if channel in chs_deltas
                else _locale_deltas(base_docs["CHS"], old_docs["CHS"], new_docs["CHS"], texts)
            )
            en_delta = _locale_deltas(base_docs["EN"], old_docs["EN"], new_docs["EN"], texts)
            changed_keys: dict[Locale, set[str]] = {"CHS": chs_delta[0], "EN": en_delta[0]}
            old_overrides: dict[Locale, dict[str, str]] = {"CHS": chs_delta[1], "EN": en_delta[1]}
            new_overrides: dict[Locale, dict[str, str]] = {"CHS": chs_delta[2], "EN": en_delta[2]}
            candidates = text_excel.plan_excel_channel_diff_filenames(
                old_reader=old_reader,
                new_reader=new_reader,
                new_filenames=set(snap_data),
                new_snapshot_data=snap_data,
                changed_textmap_keys=changed_keys,
            )
            if not candidates:
                continue
            old_vh = _derive_valid_hashes(base_valid_hashes, old_overrides, old_docs)
            new_vh = _derive_valid_hashes(base_valid_hashes, new_overrides, new_docs)
            old_spec = sources_timeline.reader_to_spec(old_reader, _EXCEL_PATHS)
            new_spec = sources_timeline.reader_to_spec(new_reader, _EXCEL_PATHS)
            if old_spec is not None and new_spec is not None and len(candidates) >= 8:
                changed_lists = {loc: list(keys) for loc, keys in changed_keys.items()}
                ctx = _DiffDeltaContext(
                    channel=channel,
                    old_spec=old_spec,
                    new_spec=new_spec,
                    base_paths=(base_chs_path, base_en_path),
                    old_overrides=old_overrides,
                    new_overrides=new_overrides,
                    old_valid_hashes=list(old_vh),
                    new_valid_hashes=list(new_vh),
                    changed_keys=changed_lists,
                )
                ctx_path = dump_msgpack(tmp_dir / f"ctx_{channel}.mp", ctx)
                union_changed = changed_keys["CHS"] | changed_keys["EN"]
                shard_count = min(diff_shards, len(candidates))
                for shard_idx in range(shard_count):
                    subset = candidates[shard_idx::shard_count]
                    snap_file = tmp_dir / f"snap_{channel}_{shard_idx}.mp"
                    snap_path = dump_msgpack(
                        snap_file,
                        {
                            name: _strip_refs(snap_data[name], union_changed)
                            for name in subset
                            if name in snap_data
                        },
                    )
                    diff_fut = executor.submit(
                        _run_excel_diff_task,
                        ctx_path,
                        snap_path,
                        subset,
                        str(tmp_dir / f"out_{channel}_{shard_idx}.mp"),
                    )
                    diff_futures[channel].append(diff_fut)
                    all_futures.append(diff_fut)
            else:
                serial_specs.append(
                    (
                        channel,
                        old_reader,
                        new_reader,
                        old_code,
                        new_code,
                        snap_data,
                        (old_vh, new_vh, changed_keys, candidates),
                    )
                )
        en_data = text_aggregator.finalize_from_chunk(
            en_merged,
            merged_versions=merged_versions,
            doc_id_offset=chs_distinct_count,
            capture_version_codes=capture_codes,
            pre_textmaps=en_textmaps,
        )
        del en_merged
    return chs_data, en_data, rel_excel, beta_excel, excel_first_seen, readable_titles, texts


def _run_serial(
    timeline: sources_timeline.SnapshotTimeline,
    field_mappings: tuple[schema_models.FieldMapping, schema_models.FieldMapping | None],
    substitutions: SubstitutionTable,
    capture_codes: set[int],
    serial_specs: list[_SerialDiff],
) -> _StageOutput:
    latest_rel, latest_beta = timeline.latest_rel, timeline.latest_beta
    boot: dict[
        Channel,
        tuple[SnapshotReader, schema_models.FieldMapping, dict[Locale, dict[str, str]]],
    ] = {}
    manual_by_channel: dict[Channel, dict[Locale, dict[str, str]]] = {}
    for channel, snapshot, mapping in zip(
        CHANNELS, (latest_rel, latest_beta), field_mappings, strict=True
    ):
        if snapshot and mapping:
            reader, version_label = snapshot.primary_reader, snapshot.version.label
            raw_textmaps = {
                loc: text_extractors.extract_textmap(reader, loc, version_label=version_label)
                for loc in LOCALES
            }
            boot[channel] = (reader, mapping, raw_textmaps)
            manual_by_channel[channel] = text_metadata.extract_manual_textmap_for_snapshot(
                reader, mapping, raw_textmaps
            )
    merged_manual = text_metadata.merge_manual_textmaps(
        manual_by_channel["REL"], manual_by_channel.get("BETA")
    )
    titles_by_channel = {
        channel: text_metadata.extract_readable_titles_for_snapshot(
            reader,
            mapping,
            raw_textmaps,
            manual_textmaps=merged_manual,
            substitutions=substitutions,
        )
        for channel, (reader, mapping, raw_textmaps) in boot.items()
    }
    valid_hashes_by_channel = {
        channel: text_excel.build_valid_hash_ints(
            raw_textmaps["CHS"].keys() | raw_textmaps["EN"].keys()
        )
        for channel, (_, _, raw_textmaps) in boot.items()
    }
    readable_titles = text_metadata.merge_readable_titles(
        titles_by_channel["REL"], titles_by_channel.get("BETA")
    )
    boot.clear()
    rel_excel = text_excel.extract_excel_snapshot_data(
        latest_rel.primary_reader, (), valid_text_hashes=valid_hashes_by_channel["REL"]
    )
    beta_excel = (
        text_excel.extract_excel_snapshot_data(
            latest_beta.primary_reader, (), valid_text_hashes=valid_hashes_by_channel["BETA"]
        )
        if latest_beta and "BETA" in valid_hashes_by_channel
        else None
    )
    excel_first_seen = text_excel.collect_excel_first_seen_codes(
        [(snap.version.code, snap.primary_reader) for snap in timeline.snapshots]
    )
    entries: list[_StreamEntry] = [
        (
            idx,
            snap.version,
            snap.seq_idx,
            snap.primary_reader,
            snap.readable_reader if _has_own_readable(snap) else None,
            snap.readable_is_supplementary,
            _has_own_subtitle(snap),
        )
        for idx, snap in enumerate(timeline.snapshots)
    ]
    chs_agg, en_agg = (
        _stream_into_aggregator(entries, loc, merged_manual[loc], substitutions, capture_codes)
        for loc in LOCALES
    )
    merged_versions = _merge_versions(chs_agg.version_presence(), en_agg.version_presence())
    chs_data = chs_agg.finalize(merged_versions=merged_versions, doc_id_offset=0)
    en_data = en_agg.finalize(
        merged_versions=merged_versions, doc_id_offset=len(chs_data.distinct_texts)
    )
    texts = [
        "",
        *(dt.text for dt in chs_data.distinct_texts),
        *(dt.text for dt in en_data.distinct_texts),
    ]
    serial_specs.extend(
        (*spec, None) for spec in _diff_specs_for(timeline, chs_data, rel_excel, beta_excel)
    )
    return chs_data, en_data, rel_excel, beta_excel, excel_first_seen, readable_titles, texts


def run_text_pipeline(
    timeline: sources_timeline.SnapshotTimeline,
    *,
    substitutions: SubstitutionTable,
    schemas: str
    | Path
    | Mapping[int, schema_models.FieldMapping]
    | Mapping[str, schema_models.FieldMapping],
    max_workers: int | None = None,
) -> TextPipelineResult:
    latest_rel, latest_beta, snapshots = (
        timeline.latest_rel,
        timeline.latest_beta,
        timeline.snapshots,
    )
    rel_map = resolve_field_mapping(schemas, latest_rel.version)
    beta_map = (
        resolve_field_mapping(schemas, latest_beta.version) if latest_beta is not None else None
    )

    def _effective_source_codes(
        target_snap: sources_timeline.Snapshot | None,
        base_snap: sources_timeline.Snapshot | None,
    ) -> set[int]:
        if target_snap is None or base_snap is None:
            return set()
        codes = {base_snap.version.code}
        candidates = [
            snap
            for snap in snapshots
            if snap.seq_idx < base_snap.seq_idx
            and (base_snap.version.channel == "BETA" or snap.version.channel == "REL")
        ]
        for has_fn in (
            lambda s: s.has_textmap,
            lambda s: _has_own_readable(s) and s.has_readable,
            lambda s: s.has_subtitle,
        ):
            if has_fn(target_snap) and not has_fn(base_snap):
                for snap in reversed(candidates):
                    if has_fn(snap):
                        codes.add(snap.version.code)
                        break
        return codes

    capture_codes = (
        {snap.version.code for snap in (latest_rel, latest_beta) if snap}
        | _effective_source_codes(latest_rel, timeline.previous_rel)
        | _effective_source_codes(latest_beta, timeline.previous_beta_base)
    )
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    worker_cap = (
        max_workers if max_workers is not None else resolve_build_concurrency().text_workers
    )
    workers = 1 if len(snapshots) <= 1 else max(1, min(worker_cap, len(snapshots)))
    tasks_by_locale: dict[Locale, list[_SnapshotTask]] | None = None
    if workers > 1:
        optional_tasks = {
            loc: [_snapshot_to_task(snap, loc) for snap in snapshots] for loc in LOCALES
        }
        if all(
            all(task is not None for task in task_list) for task_list in optional_tasks.values()
        ):
            tasks_by_locale = {
                loc: [task for task in task_list if task is not None]
                for loc, task_list in optional_tasks.items()
            }

    with contextlib.ExitStack() as stack:
        all_futures: list[_AnyFuture] = []
        diff_futures: dict[Channel, list[Future[str]]] = {"REL": [], "BETA": []}
        serial_specs: list[_SerialDiff] = []
        try:
            if tasks_by_locale is not None:
                tmp_dir = Path(
                    stack.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix="homodgcat_text_", ignore_cleanup_errors=True
                        )
                    )
                )
                executor = stack.enter_context(spawn_executor(workers))
                (
                    chs_data,
                    en_data,
                    rel_excel,
                    beta_excel,
                    excel_first_seen,
                    readable_titles,
                    texts,
                ) = _run_parallel(
                    executor,
                    tmp_dir,
                    workers,
                    timeline,
                    tasks_by_locale,
                    rel_map,
                    beta_map,
                    substitutions,
                    capture_codes,
                    diff_futures,
                    all_futures,
                    serial_specs,
                )
            else:
                (
                    chs_data,
                    en_data,
                    rel_excel,
                    beta_excel,
                    excel_first_seen,
                    readable_titles,
                    texts,
                ) = _run_serial(
                    timeline, (rel_map, beta_map), substitutions, capture_codes, serial_specs
                )

            with _suspend_gc():
                distinct_texts = chs_data.distinct_texts
                distinct_texts.extend(en_data.distinct_texts)
                text_records = chs_data.text_records
                text_records.extend(en_data.text_records)
                captured = dict(chs_data.captured_snapshots)
                for ver_code, pair_map in en_data.captured_snapshots.items():
                    captured.setdefault(ver_code, {}).update(pair_map)
                excel_files, excel_refs, excel_file_contents = text_excel.merge_excel_snapshot_data(
                    rel_excel,
                    beta_excel,
                    first_seen_codes=excel_first_seen,
                    default_rel_code=chs_data.latest_rel_code or 0,
                    default_beta_code=chs_data.latest_beta_code or 0,
                )
                serial_diffs: dict[Channel, list[bundle_models.ExcelDiffRow]] = {
                    "REL": [],
                    "BETA": [],
                }
                for (
                    channel,
                    old_reader,
                    new_reader,
                    old_code,
                    new_code,
                    snap_data,
                    extra,
                ) in serial_specs:
                    s_old_vh, s_new_vh, s_changed, s_candidates = extra or (None, None, None, None)
                    old_textmaps = _snapshot_textmaps(captured, old_code, texts)
                    new_textmaps = _snapshot_textmaps(captured, new_code, texts)
                    serial_diffs[channel].extend(
                        text_excel.build_excel_channel_diffs(
                            channel=channel,
                            old_reader=old_reader,
                            new_reader=new_reader,
                            old_textmaps=old_textmaps,
                            new_textmaps=new_textmaps,
                            new_filenames=set(snap_data),
                            new_snapshot_data=snap_data,
                            old_valid_text_hashes=s_old_vh,
                            new_valid_text_hashes=s_new_vh,
                            changed_textmap_keys=s_changed,
                            filenames_subset=s_candidates,
                        )
                    )
                changelog_entries = build_changelogs(
                    captured_snapshots=captured,
                    latest_rel_code=chs_data.latest_rel_code,
                    previous_rel_code=chs_data.previous_rel_code,
                    latest_beta_code=chs_data.latest_beta_code,
                    previous_beta_base_code=chs_data.previous_beta_base_code,
                    distinct_text_by_doc_id=_ListDocTextMapping(texts),
                )
                del texts, rel_excel, beta_excel
                excel_diffs: list[bundle_models.ExcelDiffRow] = []
                for channel in CHANNELS:
                    rows = list(serial_diffs[channel])
                    for diff_fut in diff_futures[channel]:
                        rows.extend(
                            load_msgpack(
                                diff_fut.result(), list[bundle_models.ExcelDiffRow], unlink=True
                            )
                        )
                    rows.sort(key=lambda row: (row.filename, 0 if row.locale == "CHS" else 1))
                    excel_diffs.extend(rows)
        except BaseException:
            for fut in all_futures:
                fut.cancel()
            raise

    latest_rel_code, previous_rel_code = chs_data.latest_rel_code, chs_data.previous_rel_code
    latest_rel_doc_ids = (
        {loc: captured[latest_rel_code].get((loc, "TextMap"), {}) for loc in LOCALES}
        if latest_rel_code is not None and latest_rel_code in captured
        else None
    )
    latest_rel_subtitle_doc_ids: dict[Locale, dict[str, int]] | None = None
    if latest_rel_code is not None:
        sub_doc_ids: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
        for rec in text_records:
            if rec.text_source == "Subtitle" and rec.in_latest_rel:
                sub_doc_ids[rec.locale][rec.text_key] = rec.doc_id
        latest_rel_subtitle_doc_ids = sub_doc_ids
    return TextPipelineResult(
        versions=chs_data.versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=readable_titles,
        excel_files=excel_files,
        excel_refs=excel_refs,
        excel_file_contents=excel_file_contents,
        excel_diffs=excel_diffs,
        changelog_entries=changelog_entries,
        latest_rel_code=latest_rel_code,
        previous_rel_code=previous_rel_code,
        latest_beta_code=chs_data.latest_beta_code,
        previous_beta_base_code=chs_data.previous_beta_base_code,
        effective_latest_rel=chs_data.effective_latest_rel,
        effective_latest_beta=chs_data.effective_latest_beta,
        latest_rel_textmap_doc_ids=latest_rel_doc_ids,
        latest_rel_subtitle_doc_ids=latest_rel_subtitle_doc_ids,
    )
