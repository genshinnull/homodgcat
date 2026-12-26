from __future__ import annotations

import contextlib
import gc
import tempfile
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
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
from homodgcat.sources.git_reader import GitSnapshotReader, batch_tree_object_sizes
from homodgcat.text import aggregator as text_aggregator
from homodgcat.text import excel as text_excel
from homodgcat.text import extractors as text_extractors
from homodgcat.text import metadata as text_metadata
from homodgcat.text.changelog import build_changelogs
from homodgcat.text.models import TextBootDataLike, TextPipelineResult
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


@dataclass(frozen=True, slots=True)
class _ChunkDiffDumpSpec:
    base_code: int
    base_out_path: str
    base_vh_out_path: str
    rel_old_code: int | None
    rel_delta_out_path: str | None
    beta_new_code: int | None
    beta_delta_out_path: str | None


class _LocaleDiffDeltaDump(msgspec.Struct):
    changed_keys: list[str]
    old_overrides: dict[str, str]
    new_overrides: dict[str, str]
    old_vh_add: list[int]
    old_vh_rem: list[int]


class _DiffDeltaContext(msgspec.Struct):
    channel: Channel
    old_spec: sources_timeline.SnapshotReaderSpec
    base_paths: tuple[str, str]
    old_overrides: dict[Locale, dict[str, str]]
    new_overrides: dict[Locale, dict[str, str]]
    old_valid_hashes: list[int]
    changed_keys: dict[Locale, list[str]]


_diff_base_cache: dict[tuple[str, str], dict[Locale, dict[str, str]]] = {}
_diff_ctx_cache: dict[
    str,
    tuple[
        _DiffDeltaContext,
        set[int],
        dict[Locale, set[str]],
        dict[Locale, Mapping[str, str]],
        dict[Locale, Mapping[str, str]],
    ],
] = {}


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
type _BootResult = tuple[dict[str, str], dict[str, str], list[tuple[str, str, int]], bool]
type _ChunkResult = tuple[str, list[bundle_models.VersionRow], bool, bool, bool]
type _LocaleDelta = tuple[set[str], dict[str, str], dict[str, str]]
type _DiffExtra = tuple[set[int], dict[Locale, set[str]], list[str]] | None
type _SerialDiff = tuple[Channel, SnapshotReader, int, int, _ExcelSnapshotMap, _DiffExtra]
type _AnyFuture = Future[None] | Future[_BootResult] | Future[_ChunkResult] | Future[str]
type _StageOutput = tuple[
    text_aggregator.AggregatedTextData,
    text_aggregator.AggregatedTextData,
    _ExcelSnapshotMap,
    _ExcelSnapshotMap | None,
    dict[str, int],
    list[bundle_models.ReadableTitleRow],
    list[str],
    list[bundle_models.ChangelogEntryRow] | None,
    tuple[
        list[bundle_models.ExcelFileRow],
        list[bundle_models.ExcelRefRow],
        list[bundle_models.ExcelFileContentRow],
    ]
    | None,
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
    return snapshot.readable_version == snapshot.version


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
    items: Sequence[T],
    requested_chunks: int,
    group_keys: Sequence[str],
    *,
    tail_start_idx: int | None = None,
) -> list[list[T]]:
    total = len(items)
    chunk_count = max(1, min(requested_chunks, total))
    if chunk_count <= 1:
        return [list(items)] if total else []
    tail_chunk: list[T] | None = None
    if (
        tail_start_idx is not None
        and chunk_count >= 2
        and (chunk_count - 1) <= tail_start_idx < total
        and (total - tail_start_idx) <= max(6, total // chunk_count + 2)
    ):
        tail_chunk = list(items[tail_start_idx:])
        items = items[:tail_start_idx]
        group_keys = group_keys[:tail_start_idx]
        total = len(items)
        chunk_count -= 1
        if chunk_count == 1:
            return [list(items), tail_chunk]
    denom = max(1, total - 1)
    weights = [1.0 + 4.0 * ((idx / denom) ** 2.8) for idx in range(total)]
    prefix_w = [0.0] * (total + 1)
    prefix_sw = [0.0] * (total + 1)
    for idx in range(total):
        prefix_w[idx + 1] = prefix_w[idx] + weights[idx]
        switch_pen = (
            (4.0 * weights[idx]) if (idx > 1 and group_keys[idx] != group_keys[idx - 1]) else 0.0
        )
        prefix_sw[idx + 1] = prefix_sw[idx] + switch_pen

    inf = float("inf")
    dp = [[inf] * (total + 1) for _ in range(chunk_count + 1)]
    parent = [[-1] * (total + 1) for _ in range(chunk_count + 1)]
    dp[0][0] = 0.0
    for k in range(1, chunk_count + 1):
        first_bias = 1.30 if k == 1 else 1.0
        for end in range(k, total - (chunk_count - k) + 1):
            best = inf
            best_start = -1
            prev_row = dp[k - 1]
            pw_end = prefix_w[end]
            psw_end = prefix_sw[end]
            for start in range(k - 1, end):
                seg = (
                    (pw_end - prefix_w[start])
                    + 0.8 * weights[start]
                    + (psw_end - prefix_sw[start + 1])
                ) * first_bias
                cost = max(prev_row[start], seg)
                if cost < best:
                    best = cost
                    best_start = start
            dp[k][end] = best
            parent[k][end] = best_start

    bounds: list[tuple[int, int]] = []
    cur = total
    for k in range(chunk_count, 0, -1):
        start = parent[k][cur]
        bounds.append((start, cur))
        cur = start
    bounds.reverse()
    partitions = [list(items[start:end]) for start, end in bounds]
    if tail_chunk is not None:
        partitions.append(tail_chunk)
    return partitions


def _submit_order(count: int) -> list[int]:
    if count <= 2:
        return list(reversed(range(count)))
    if count == 3:
        return [2, 0, 1]
    if count == 6:
        return [5, 0, 4, 1, 2, 3]
    return [count - 1, 0, count - 2, *(idx for idx in range(count - 3, 0, -1))]


def _snapshot_group_keys(tasks: Sequence[_SnapshotTask]) -> list[str]:
    by_repo: dict[str, list[tuple[int, str]]] = {}
    for idx, task in enumerate(tasks):
        if task.primary.kind == "git" and task.primary.commit_sha:
            by_repo.setdefault(task.primary.path, []).append((idx, task.primary.commit_sha))
    if not by_repo:
        return [task.primary.path for task in tasks]
    buckets = [0] * len(tasks)
    if len(by_repo) == 1:
        repo, items = next(iter(by_repo.items()))
        sizes = batch_tree_object_sizes(Path(repo), [sha for _, sha in items], "TextMap")
        for (idx, _), sz in zip(items, sizes, strict=True):
            buckets[idx] = sz // 512
    else:
        repo_items = list(by_repo.items())

        def _query_repo(item: tuple[str, list[tuple[int, str]]]) -> list[int]:
            repo_path, entries = item
            return batch_tree_object_sizes(Path(repo_path), [sha for _, sha in entries], "TextMap")

        with ThreadPoolExecutor(max_workers=min(4, len(repo_items))) as pool:
            all_sizes = list(pool.map(_query_repo, repo_items))
        for (_, items), sizes in zip(repo_items, all_sizes, strict=True):
            for (idx, _), sz in zip(items, sizes, strict=True):
                buckets[idx] = sz // 512
    return [f"{task.primary.path}|{buckets[idx]}" for idx, task in enumerate(tasks)]


def _lpt_shards[T](items: Sequence[tuple[T, int]], shard_count: int) -> list[list[T]]:
    count = max(1, min(shard_count, len(items)))
    if count <= 1:
        return [[item for item, _ in items]] if items else []
    ordered = sorted(enumerate(items), key=lambda pair: (-pair[1][1], pair[0]))
    buckets: list[list[T]] = [[] for _ in range(count)]
    loads = [0] * count
    for _, (item, weight) in ordered:
        lightest = min(range(count), key=loads.__getitem__)
        buckets[lightest].append(item)
        loads[lightest] += max(1, weight)
    return [
        bucket
        for _, bucket in sorted(zip(loads, buckets, strict=True), key=lambda pair: -pair[0])
        if bucket
    ]


def _dump_diff_delta_from_overrides(
    base: Mapping[str, str],
    overrides: dict[str, str],
    *,
    other_is_old: bool,
    out_path: str,
) -> None:
    if other_is_old:
        old_add_keys = [key for key, val in overrides.items() if val and key not in base]
        old_rem_keys = [key for key, val in overrides.items() if not val and key in base]
        old_vh_add = list(text_excel.build_valid_hash_ints(old_add_keys)) if old_add_keys else []
        old_vh_rem = list(text_excel.build_valid_hash_ints(old_rem_keys)) if old_rem_keys else []
    else:
        old_vh_add = []
        old_vh_rem = []
    dump_msgpack(
        out_path,
        _LocaleDiffDeltaDump(
            changed_keys=list(overrides),
            old_overrides=overrides if other_is_old else {},
            new_overrides={} if other_is_old else overrides,
            old_vh_add=old_vh_add,
            old_vh_rem=old_vh_rem,
        ),
    )


def _dump_diff_delta(
    base: dict[str, str],
    other: dict[str, str],
    *,
    other_is_old: bool,
    out_path: str,
) -> None:
    base_get = base.get
    overrides = {key: val for key, val in other.items() if base_get(key) != val}
    overrides.update(dict.fromkeys(base.keys() - other.keys(), ""))
    _dump_diff_delta_from_overrides(base, overrides, other_is_old=other_is_old, out_path=out_path)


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
    diff_dump: _ChunkDiffDumpSpec | None = None,
) -> tuple[text_aggregator.TextAggregator, bool, bool, bool]:
    aggregator = text_aggregator.TextAggregator(
        capture_version_codes=capture_codes, locales=(locale,)
    )
    readable_official_cache: dict[str, str] = {}
    readable_supp_cache: dict[str, str] = {}
    subtitle_cache: dict[str, str] = {}
    textmap_delta_state = text_extractors.TextMapDeltaState()
    base_texts: dict[str, str] | None = None
    rel_old_texts: dict[str, str] | None = None
    tracking_rel = False
    rel_fallback_needed = False
    rel_touched: set[str] = set()
    rel_pre_texts: dict[str, str] = {}
    tracking_beta = False
    beta_fallback_needed = False
    beta_touched: set[str] = set()
    base_dumped = rel_delta_dumped = beta_delta_dumped = False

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
        is_delta, removed_keys, changed_or_full = text_extractors.extract_textmap_delta(
            primary_reader,
            locale,
            version_label=version_label,
            state=textmap_delta_state,
        )
        if tracking_rel and not rel_fallback_needed:
            if is_delta:
                new_touched = (removed_keys | changed_or_full.keys()) - rel_touched
                if new_touched:
                    rel_pre_texts.update(
                        aggregator.active_textmap_texts_for_keys(locale, new_touched)
                    )
                    rel_touched.update(new_touched)
            else:
                rel_old_texts = aggregator.active_textmap_texts(locale)
                rel_fallback_needed = True
        if tracking_beta and not beta_fallback_needed:
            if is_delta:
                beta_touched.update(removed_keys)
                beta_touched.update(changed_or_full)
            else:
                beta_fallback_needed = True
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
        aggregator.add_locale_snapshot_with_textmap_delta(
            version=version,
            seq_idx=seq_idx,
            bit_idx=bit_idx,
            locale=locale,
            is_delta=is_delta,
            removed_textmap_keys=removed_keys,
            changed_or_full_textmap=changed_or_full,
            normalize_textmap=_normalize_batch,
            raw_readable=raw_readable,
            raw_subtitle=raw_subtitle,
        )
        del removed_keys, changed_or_full, raw_readable, raw_subtitle
        if diff_dump is not None:
            code = version.code
            if (
                diff_dump.rel_old_code is not None
                and code == diff_dump.rel_old_code
                and diff_dump.rel_delta_out_path is not None
            ):
                tracking_rel = True
            if code == diff_dump.base_code:
                base_texts = aggregator.active_textmap_texts(locale)
                dump_msgpack(diff_dump.base_out_path, base_texts)
                dump_msgpack(
                    diff_dump.base_vh_out_path,
                    list(text_excel.build_valid_hash_ints(base_texts.keys())),
                )
                base_dumped = True
                if tracking_rel and not rel_delta_dumped and diff_dump.rel_delta_out_path:
                    if rel_fallback_needed and rel_old_texts is not None:
                        _dump_diff_delta(
                            base_texts,
                            rel_old_texts,
                            other_is_old=True,
                            out_path=diff_dump.rel_delta_out_path,
                        )
                    else:
                        base_get = base_texts.get
                        pre_get = rel_pre_texts.get
                        rel_overrides = {
                            key: old_val
                            for key in rel_touched
                            if (old_val := pre_get(key, "")) != base_get(key, "")
                        }
                        _dump_diff_delta_from_overrides(
                            base_texts,
                            rel_overrides,
                            other_is_old=True,
                            out_path=diff_dump.rel_delta_out_path,
                        )
                    rel_delta_dumped = True
                    tracking_rel = False
                    rel_old_texts = None
                    rel_pre_texts.clear()
                    rel_touched.clear()
                if diff_dump.beta_new_code is not None and diff_dump.beta_delta_out_path:
                    tracking_beta = True
            if (
                diff_dump.beta_new_code is not None
                and code == diff_dump.beta_new_code
                and base_texts is not None
                and not beta_delta_dumped
                and diff_dump.beta_delta_out_path is not None
            ):
                if beta_fallback_needed:
                    beta_new_texts = aggregator.active_textmap_texts(locale)
                    _dump_diff_delta(
                        base_texts,
                        beta_new_texts,
                        other_is_old=False,
                        out_path=diff_dump.beta_delta_out_path,
                    )
                    del beta_new_texts
                else:
                    beta_vals = aggregator.active_textmap_texts_for_keys(locale, beta_touched)
                    base_get = base_texts.get
                    beta_get = beta_vals.get
                    beta_overrides = {
                        key: new_val
                        for key in beta_touched
                        if (new_val := beta_get(key, "")) != base_get(key, "")
                    }
                    _dump_diff_delta_from_overrides(
                        base_texts,
                        beta_overrides,
                        other_is_old=False,
                        out_path=diff_dump.beta_delta_out_path,
                    )
                beta_delta_dumped = True
                tracking_beta = False
                beta_touched.clear()
    del base_texts, rel_old_texts
    return aggregator, base_dumped, rel_delta_dumped, beta_delta_dumped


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
        excel_files = (
            text_excel.list_eligible_excel_files_with_sizes(reader) if want_excel_files else []
        )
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
    diff_dump: _ChunkDiffDumpSpec | None = None,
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

        aggregator, base_dumped, rel_delta_dumped, beta_delta_dumped = _stream_into_aggregator(
            _iter_entries(), locale, manual_textmap, substitutions, set(), diff_dump=diff_dump
        )
        versions, chunk = aggregator.version_presence(), aggregator.export_chunk(locale)
        del aggregator
        dump_msgpack(out_path, chunk)
        del chunk
        return out_path, versions, base_dumped, rel_delta_dumped, beta_delta_dumped


def _run_merge_worker(paths: list[str], locale: Locale, out_path: str) -> str:
    with _suspend_gc():
        merger = text_aggregator.ChunkMerger(locale=locale)
        for path in paths:
            chunk = load_msgpack(path, text_aggregator.ChunkAggregationData, unlink=True)
            merger.merge_chunk(chunk)
            del chunk
        merged_chunk = merger.export_chunk()
        del merger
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


def _run_excel_dual_snapshot_task(
    rel_spec: sources_timeline.SnapshotReaderSpec,
    beta_spec: sources_timeline.SnapshotReaderSpec,
    rel_vh_path: str,
    beta_vh_path: str,
    items: list[tuple[int, str, str]],
    out_path: str,
) -> str:
    with sources_timeline.git_sessions() as sessions, _suspend_gc():
        rel_vh = set(load_msgpack(rel_vh_path, list[int]))
        beta_vh = set(load_msgpack(beta_vh_path, list[int]))
        rel_reader = sources_timeline.open_reader_from_spec(rel_spec, sessions)
        beta_reader = sources_timeline.open_reader_from_spec(beta_spec, sessions)
        rel_out, beta_out = text_excel.extract_excel_dual_snapshot_data(
            rel_reader,
            beta_reader,
            rel_valid_hashes=rel_vh,
            beta_valid_hashes=beta_vh,
            items=items,
        )
        return dump_msgpack(out_path, (rel_out, beta_out))


def _collect_excel_first_seen_local(
    items: list[tuple[int, sources_timeline.SnapshotReaderSpec]],
) -> dict[str, int]:
    if not items:
        return {}
    if len(items) <= 1:
        with sources_timeline.git_sessions() as sessions:
            snapshots = [
                (version_code, sources_timeline.open_reader_from_spec(spec, sessions))
                for version_code, spec in items
            ]
            return text_excel.collect_excel_first_seen_codes(snapshots)

    def _list_snapshot_excel(spec: sources_timeline.SnapshotReaderSpec) -> Sequence[str]:
        return sources_timeline.open_reader_from_spec(spec, {}).list_files("ExcelBinOutput")

    first_seen: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        results = list(pool.map(_list_snapshot_excel, (spec for _, spec in items)))
    for (version_code, _), paths in zip(items, results, strict=True):
        for path in paths:
            if (filename := text_excel.eligible_excel_name(path)) is not None:
                first_seen.setdefault(filename, version_code)
    return first_seen


def _load_diff_ctx(
    ctx_path: str,
) -> tuple[
    _DiffDeltaContext,
    set[int],
    dict[Locale, set[str]],
    dict[Locale, Mapping[str, str]],
    dict[Locale, Mapping[str, str]],
]:
    if (cached_ctx := _diff_ctx_cache.get(ctx_path)) is not None:
        return cached_ctx
    ctx = load_msgpack(ctx_path, _DiffDeltaContext)
    cached_base = _diff_base_cache.get(ctx.base_paths)
    if cached_base is None:
        base_textmaps: dict[Locale, dict[str, str]] = {
            "CHS": load_msgpack(ctx.base_paths[0], dict[str, str]),
            "EN": load_msgpack(ctx.base_paths[1], dict[str, str]),
        }
        _diff_base_cache.clear()
        _diff_base_cache[ctx.base_paths] = base_textmaps
    else:
        base_textmaps = cached_base

    def _apply_overrides(
        overrides: Mapping[Locale, dict[str, str]],
    ) -> dict[Locale, Mapping[str, str]]:
        return {
            loc: _DeltaTextMap(base_textmaps[loc], delta)
            if (delta := overrides[loc])
            else base_textmaps[loc]
            for loc in LOCALES
        }

    old_vh = set(ctx.old_valid_hashes)
    changed_keys = {loc: set(keys) for loc, keys in ctx.changed_keys.items()}
    old_textmaps = _apply_overrides(ctx.old_overrides)
    new_textmaps = _apply_overrides(ctx.new_overrides)
    cached_ctx = (ctx, old_vh, changed_keys, old_textmaps, new_textmaps)
    if len(_diff_ctx_cache) >= 4:
        _diff_ctx_cache.clear()
    _diff_ctx_cache[ctx_path] = cached_ctx
    return cached_ctx


def _run_excel_diff_task(ctx_path: str, snap_path: str, subset: list[str], out_path: str) -> str:
    return _run_excel_joint_diff_task([(ctx_path, snap_path, subset)], out_path)


def _run_excel_joint_diff_task(
    jobs: list[tuple[str, str, list[str]]],
    out_path: str,
) -> str:
    with sources_timeline.git_sessions() as sessions, _suspend_gc():
        all_rows: list[bundle_models.ExcelDiffRow] = []
        for ctx_path, snap_path, subset in jobs:
            ctx, old_vh, changed_keys, old_textmaps, new_textmaps = _load_diff_ctx(ctx_path)
            snap = load_msgpack(snap_path, dict[str, text_excel.ExcelSnapshotFileData], unlink=True)
            old_reader = sources_timeline.open_reader_from_spec(ctx.old_spec, sessions)
            all_rows.extend(
                text_excel.build_excel_channel_diffs(
                    channel=ctx.channel,
                    old_reader=old_reader,
                    old_textmaps=old_textmaps,
                    new_textmaps=new_textmaps,
                    new_snapshot_data=snap,
                    old_valid_text_hashes=old_vh,
                    changed_textmap_keys=changed_keys,
                    filenames_subset=subset,
                )
            )
        return dump_msgpack(out_path, all_rows)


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
) -> list[tuple[Channel, SnapshotReader, int, int, _ExcelSnapshotMap]]:
    return [
        (channel, old_snap.primary_reader, old_code, new_code, snap_data)
        for channel, old_snap, new_snap, old_code, new_code, snap_data in zip(
            CHANNELS,
            (timeline.previous_rel, timeline.latest_rel),
            (timeline.latest_rel, timeline.latest_beta),
            (chs_data.previous_rel_code, chs_data.latest_rel_code),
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
    diff_futures: list[Future[str]],
    all_futures: list[_AnyFuture],
    serial_specs: list[_SerialDiff],
    preloaded_boot: Mapping[Channel, TextBootDataLike] | None = None,
    warm_pool: bool = False,
) -> _StageOutput:
    snapshots, latest_rel, latest_beta = (
        timeline.snapshots,
        timeline.latest_rel,
        timeline.latest_beta,
    )
    chunks_per_locale = (
        min(_MAX_CHUNKS_PER_LOCALE, max(1, (workers + 2) // 2))
        if workers >= 8
        else min(_MAX_CHUNKS_PER_LOCALE, max(1, workers // 2))
    )
    locale_workers: dict[Locale, int] = {
        "CHS": chunks_per_locale,
        "EN": min(_MAX_CHUNKS_PER_LOCALE, max(chunks_per_locale, workers - workers // 2)),
    }
    group_keys = _snapshot_group_keys(tasks["CHS"])
    tail_start_idx: int | None = None
    if latest_rel.has_textmap and timeline.previous_rel is not None:
        prev_code = timeline.previous_rel.version.code
        for idx, snap in enumerate(snapshots):
            if snap.version.code == prev_code:
                tail_start_idx = idx
                break
    chunks_by_locale = {
        loc: _partition_weighted(
            [
                (idx, snap.version, snap.seq_idx, task)
                for idx, (snap, task) in enumerate(zip(snapshots, tasks[loc], strict=True))
            ],
            min(locale_workers[loc], max(1, len(snapshots) // 2)) if locale_workers[loc] > 1 else 1,
            group_keys,
            tail_start_idx=tail_start_idx,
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

    rel_preboot = preloaded_boot.get("REL") if preloaded_boot is not None else None
    beta_preboot = (
        preloaded_boot.get("BETA")
        if preloaded_boot is not None and latest_beta and beta_map
        else None
    )
    rel_en_vh_path = str(tmp_dir / "vh_re.mp")
    beta_chs_vh_path = str(tmp_dir / "vh_bc.mp")
    beta_en_vh_path = str(tmp_dir / "vh_be.mp")
    str_meta: dict[Future[str], str] = {}
    first_seen_items = [
        (snap.version.code, spec)
        for snap in snapshots
        if (spec := sources_timeline.reader_to_spec(snap.primary_reader, _EXCEL_PATHS)) is not None
    ]
    rel_en_future: Future[_BootResult] | None = None
    if rel_preboot is None:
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
    if latest_beta and beta_map and beta_boot_spec and beta_preboot is None:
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
    if not warm_pool and (rel_en_future is not None or beta_chs_future is not None):
        all_futures.extend(
            executor.submit(_noop_warmup) for _ in range(max(0, workers - len(all_futures)))
        )

    rel_reader = sources_timeline.narrow_reader(latest_rel.primary_reader, _BOOT_PATHS)
    rel_eligible = text_excel.list_eligible_excel_files_with_sizes(rel_reader)
    rel_en_has_hashes = False
    rel_raw_chs: dict[str, str] | None = None
    rel_manual: dict[Locale, dict[str, str]]
    rel_title_textmaps: dict[Locale, Mapping[str, str]]
    if rel_preboot is not None:
        rel_manual = {loc: dict(rel_preboot.manual_textmap.get(loc, {})) for loc in LOCALES}
        rel_title_textmaps = {loc: rel_preboot.title_textmaps.get(loc, {}) for loc in LOCALES}
        rel_valid_hashes: set[int] = set(rel_preboot.valid_hash_ints)
    else:
        assert rel_en_future is not None
        rel_raw_chs = text_extractors.extract_textmap(
            rel_reader, "CHS", version_label=latest_rel.version.label
        )
        rel_manual_chs = text_metadata.extract_manual_textmap_for_snapshot(
            rel_reader, rel_map, {"CHS": rel_raw_chs}
        )["CHS"]
        rel_valid_hashes = text_excel.build_valid_hash_ints(rel_raw_chs.keys())
        rel_manual_en, rel_title_en, _, rel_en_has_hashes = rel_en_future.result()
        rel_manual = {"CHS": rel_manual_chs, "EN": rel_manual_en}
        rel_title_textmaps = {"CHS": rel_raw_chs, "EN": rel_title_en}
    beta_manual: dict[Locale, dict[str, str]] | None = None
    beta_title_textmaps: dict[Locale, Mapping[str, str]] | None = None
    beta_eligible: list[tuple[str, str, int]] = []
    beta_chs_has_hashes = beta_en_has_hashes = beta_has_hashes = False
    if beta_preboot is not None and latest_beta:
        beta_manual = {loc: dict(beta_preboot.manual_textmap.get(loc, {})) for loc in LOCALES}
        beta_title_textmaps = {loc: beta_preboot.title_textmaps.get(loc, {}) for loc in LOCALES}
        beta_eligible = text_excel.list_eligible_excel_files_with_sizes(
            sources_timeline.narrow_reader(latest_beta.primary_reader, _EXCEL_PATHS)
        )
    elif beta_chs_future and beta_en_future:
        beta_man_chs, beta_title_chs, beta_eligible, beta_chs_has_hashes = beta_chs_future.result()
        beta_man_en, beta_title_en, _, beta_en_has_hashes = beta_en_future.result()
        beta_manual = {"CHS": beta_man_chs, "EN": beta_man_en}
        beta_title_textmaps = {"CHS": beta_title_chs, "EN": beta_title_en}
    merged_manual = text_metadata.merge_manual_textmaps(rel_manual, beta_manual)

    base_chs_path, base_en_path = str(tmp_dir / "base_chs.mp"), str(tmp_dir / "base_en.mp")
    base_paths_by_loc: dict[Locale, str] = {"CHS": base_chs_path, "EN": base_en_path}
    base_vh_paths: dict[Locale, str] = {
        "CHS": str(tmp_dir / "base_vh_chs.mp"),
        "EN": str(tmp_dir / "base_vh_en.mp"),
    }
    delta_paths: dict[tuple[Channel, Locale], str] = {
        ("REL", "CHS"): str(tmp_dir / "delta_REL_chs.mp"),
        ("REL", "EN"): str(tmp_dir / "delta_REL_en.mp"),
        ("BETA", "CHS"): str(tmp_dir / "delta_BETA_chs.mp"),
        ("BETA", "EN"): str(tmp_dir / "delta_BETA_en.mp"),
    }
    latest_rel_code = latest_rel.version.code
    previous_rel_code = timeline.previous_rel.version.code if timeline.previous_rel else None
    latest_beta_code = latest_beta.version.code if latest_beta else None

    chunk_meta: dict[Future[_ChunkResult], tuple[Locale, int]] = {}
    chs_chunks, en_chunks = chunks_by_locale["CHS"], chunks_by_locale["EN"]
    chs_order, en_order = _submit_order(len(chs_chunks)), _submit_order(len(en_chunks))
    for pos in range(max(len(chs_order), len(en_order))):
        for loc, order, chunks in (("CHS", chs_order, chs_chunks), ("EN", en_order, en_chunks)):
            if pos < len(order):
                idx = order[pos]
                out_path = str(tmp_dir / f"{loc}_{idx}.mp")
                diff_dump: _ChunkDiffDumpSpec | None = None
                if latest_rel.has_textmap:
                    chunk_codes = {ver.code for _, ver, _, _ in chunks[idx]}
                    if latest_rel_code in chunk_codes:
                        rel_old = (
                            previous_rel_code
                            if (previous_rel_code is not None and previous_rel_code in chunk_codes)
                            else None
                        )
                        beta_new = (
                            latest_beta_code
                            if (latest_beta_code is not None and latest_beta_code in chunk_codes)
                            else None
                        )
                        diff_dump = _ChunkDiffDumpSpec(
                            base_code=latest_rel_code,
                            base_out_path=base_paths_by_loc[loc],
                            base_vh_out_path=base_vh_paths[loc],
                            rel_old_code=rel_old,
                            rel_delta_out_path=(
                                delta_paths[("REL", loc)] if rel_old is not None else None
                            ),
                            beta_new_code=beta_new,
                            beta_delta_out_path=(
                                delta_paths[("BETA", loc)] if beta_new is not None else None
                            ),
                        )
                fut = executor.submit(
                    _run_chunk_worker,
                    chunks[idx],
                    loc,
                    merged_manual[loc],
                    substitutions,
                    out_path,
                    diff_dump,
                )
                chunk_meta[fut] = (loc, idx)
                all_futures.append(fut)

    if rel_en_has_hashes:
        rel_valid_hashes.update(load_msgpack(rel_en_vh_path, list[int], unlink=True))
    rel_vh_path, beta_vh_path = str(tmp_dir / "rel_vh.mp"), str(tmp_dir / "beta_vh.mp")
    if rel_has_hashes := bool(rel_valid_hashes):
        dump_msgpack(rel_vh_path, list(rel_valid_hashes))
    del rel_valid_hashes
    if beta_preboot is not None:
        beta_vh_list = list(beta_preboot.valid_hash_ints)
        if beta_has_hashes := bool(beta_vh_list):
            dump_msgpack(beta_vh_path, beta_vh_list)
        del beta_vh_list
    elif beta_chs_future and beta_en_future:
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

    excel_shards = min(4, max(2, workers // 2))
    dual_excel_shards = min(8, max(2, workers - 2))
    diff_shards = min(6, max(1, workers - 2))
    rel_excel: _ExcelSnapshotMap = {}
    beta_excel: _ExcelSnapshotMap | None = {} if latest_beta else None
    excel_remaining: dict[Channel, int] = {"REL": 0, "BETA": 0}
    if (
        rel_excel_spec
        and rel_has_hashes
        and rel_eligible
        and beta_excel_spec
        and beta_has_hashes
        and beta_eligible
        and latest_beta is not None
    ):
        rel_git = rel_reader if isinstance(rel_reader, GitSnapshotReader) else None
        beta_excel_reader = sources_timeline.narrow_reader(latest_beta.primary_reader, _EXCEL_PATHS)
        beta_git = beta_excel_reader if isinstance(beta_excel_reader, GitSnapshotReader) else None
        beta_by_name = {name: (path, size) for path, name, size in beta_eligible}
        dual_items: list[tuple[tuple[int, str, str], int]] = []
        shared_names: set[str] = set()
        for path, name, size in rel_eligible:
            beta_entry = beta_by_name.get(name)
            if (
                beta_entry is not None
                and beta_entry[0] == path
                and rel_git is not None
                and beta_git is not None
                and (rel_oid := rel_git.blob_oid(path)) is not None
                and rel_oid == beta_git.blob_oid(path)
            ):
                dual_items.append(((2, path, name), size))
                shared_names.add(name)
            else:
                dual_items.append(((0, path, name), size))
        for path, name, size in beta_eligible:
            if name not in shared_names:
                dual_items.append(((1, path, name), size))
        shards = _lpt_shards(dual_items, dual_excel_shards)
        excel_remaining["REL"] = len(shards)
        excel_remaining["BETA"] = len(shards)
        for shard_idx, subset in enumerate(shards):
            out_path = str(tmp_dir / f"DUAL_EX_{shard_idx}.mp")
            fut = executor.submit(
                _run_excel_dual_snapshot_task,
                rel_excel_spec,
                beta_excel_spec,
                rel_vh_path,
                beta_vh_path,
                subset,
                out_path,
            )
            str_meta[fut] = "DUAL_EX"
            all_futures.append(fut)
    else:
        for channel, tag, spec, has_vh, vh_path, eligible in (
            ("REL", "REL_EX", rel_excel_spec, rel_has_hashes, rel_vh_path, rel_eligible),
            ("BETA", "BETA_EX", beta_excel_spec, beta_has_hashes, beta_vh_path, beta_eligible),
        ):
            if spec and has_vh and eligible:
                shards = _lpt_shards(
                    [((path, filename), size) for path, filename, size in eligible], excel_shards
                )
                excel_remaining[channel] = len(shards)
                for shard_idx, subset in enumerate(shards):
                    out_path = str(tmp_dir / f"{tag}_{shard_idx}.mp")
                    fut = executor.submit(
                        _run_excel_snapshot_task,
                        spec,
                        vh_path,
                        subset,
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
    excel_first_seen = _collect_excel_first_seen_local(first_seen_items)

    def _submit_diff_channels(
        channel_requests: Sequence[
            tuple[
                Channel,
                SnapshotReader,
                int,
                int,
                _ExcelSnapshotMap,
                set[int],
                dict[Locale, set[str]],
                dict[Locale, dict[str, str]],
                dict[Locale, dict[str, str]],
            ]
        ],
    ) -> None:
        parallel_plans: list[tuple[Channel, str, _ExcelSnapshotMap, set[str], list[str]]] = []
        for (
            channel,
            old_reader,
            old_code,
            new_code,
            snap_data,
            old_vh,
            changed_keys,
            old_overrides,
            new_overrides,
        ) in channel_requests:
            candidates = text_excel.plan_excel_channel_diff_filenames(
                old_reader=old_reader,
                new_snapshot_data=snap_data,
                changed_textmap_keys=changed_keys,
            )
            if not candidates:
                continue
            old_spec = sources_timeline.reader_to_spec(old_reader, _EXCEL_PATHS)
            if old_spec is not None and len(candidates) >= 8:
                changed_lists = {loc: list(keys) for loc, keys in changed_keys.items()}
                ctx = _DiffDeltaContext(
                    channel=channel,
                    old_spec=old_spec,
                    base_paths=(base_chs_path, base_en_path),
                    old_overrides=old_overrides,
                    new_overrides=new_overrides,
                    old_valid_hashes=list(old_vh),
                    changed_keys=changed_lists,
                )
                ctx_path = dump_msgpack(tmp_dir / f"ctx_{channel}.mp", ctx)
                union_changed = changed_keys["CHS"] | changed_keys["EN"]
                parallel_plans.append((channel, ctx_path, snap_data, union_changed, candidates))
            else:
                serial_specs.append(
                    (
                        channel,
                        old_reader,
                        old_code,
                        new_code,
                        snap_data,
                        (old_vh, changed_keys, candidates),
                    )
                )
        if not parallel_plans:
            return
        plan_by_channel = {
            channel: (ctx_path, snap_data, union_changed)
            for channel, ctx_path, snap_data, union_changed, _ in parallel_plans
        }
        weighted_items = [
            ((channel, name), snap_data[name].byte_size)
            for channel, _, snap_data, _, candidates in parallel_plans
            for name in candidates
        ]
        shard_tag = "_".join(channel for channel, _, _, _, _ in parallel_plans)
        shards = _lpt_shards(weighted_items, diff_shards)
        for shard_idx, pair_subset in enumerate(shards):
            by_ch: dict[Channel, list[str]] = {}
            for channel, name in pair_subset:
                by_ch.setdefault(channel, []).append(name)
            jobs: list[tuple[str, str, list[str]]] = []
            for channel, subset in by_ch.items():
                ctx_path, snap_data, union_changed = plan_by_channel[channel]
                snap_file = tmp_dir / f"snap_{shard_tag}_{channel}_{shard_idx}.mp"
                snap_path = dump_msgpack(
                    snap_file,
                    {name: _strip_refs(snap_data[name], union_changed) for name in subset},
                )
                jobs.append((ctx_path, snap_path, subset))
            diff_fut = executor.submit(
                _run_excel_joint_diff_task,
                jobs,
                str(tmp_dir / f"out_{shard_tag}_{shard_idx}.mp"),
            )
            diff_futures.append(diff_fut)
            all_futures.append(diff_fut)

    with _suspend_gc():
        chs_agg = text_aggregator.ChunkMerger(locale="CHS", capture_version_codes=capture_codes)
        chs_ready: dict[int, str] = {}
        chs_next, chs_chunk_count, en_chunk_count = 0, len(chs_chunks), len(en_chunks)
        chs_tail_group = [chs_chunk_count - 2, chs_chunk_count - 1] if chs_chunk_count >= 5 else []
        chs_tail_submitted = False
        chs_tail_merged_idx: int | None = None
        en_ready: dict[int, str] = {}
        en_versions: dict[int, list[bundle_models.VersionRow]] = {}
        sub_groups = (
            [[0, 1, 2], [4, 5]]
            if en_chunk_count == 6
            else [[0, 1], [3, 4]]
            if en_chunk_count == 5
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
        base_ready: set[Locale] = set()
        delta_ready: dict[Channel, set[Locale]] = {"REL": set(), "BETA": set()}
        launched_diffs: set[Channel] = set()
        base_vh_by_loc: dict[Locale, set[int]] | None = None
        base_vh_union: set[int] | None = None
        pending: set[Future[_ChunkResult] | Future[str]] = {*chunk_meta, *str_meta}

        def _try_launch_early_diffs() -> None:
            nonlocal base_vh_by_loc, base_vh_union
            if len(base_ready) < 2:
                return
            requests: list[
                tuple[
                    Channel,
                    SnapshotReader,
                    int,
                    int,
                    _ExcelSnapshotMap,
                    set[int],
                    dict[Locale, set[str]],
                    dict[Locale, dict[str, str]],
                    dict[Locale, dict[str, str]],
                ]
            ] = []
            for channel, old_snap, old_code, new_code, snap_data in (
                ("REL", timeline.previous_rel, previous_rel_code, latest_rel_code, rel_excel),
                ("BETA", latest_rel, latest_rel_code, latest_beta_code, beta_excel),
            ):
                if (
                    channel in launched_diffs
                    or excel_remaining[channel] > 0
                    or len(delta_ready[channel]) < 2
                    or old_snap is None
                    or old_code is None
                    or new_code is None
                    or snap_data is None
                ):
                    continue
                if base_vh_by_loc is None:
                    chs_vh = set(load_msgpack(base_vh_paths["CHS"], list[int], unlink=True))
                    en_vh = set(load_msgpack(base_vh_paths["EN"], list[int], unlink=True))
                    base_vh_by_loc = {"CHS": chs_vh, "EN": en_vh}
                    base_vh_union = chs_vh | en_vh
                assert base_vh_union is not None
                delta_chs = load_msgpack(
                    delta_paths[(channel, "CHS")], _LocaleDiffDeltaDump, unlink=True
                )
                delta_en = load_msgpack(
                    delta_paths[(channel, "EN")], _LocaleDiffDeltaDump, unlink=True
                )
                if channel == "BETA":
                    old_vh = base_vh_union
                else:
                    old_chs_vh = set(base_vh_by_loc["CHS"])
                    if delta_chs.old_vh_rem:
                        old_chs_vh.difference_update(delta_chs.old_vh_rem)
                    if delta_chs.old_vh_add:
                        old_chs_vh.update(delta_chs.old_vh_add)
                    old_en_vh = set(base_vh_by_loc["EN"])
                    if delta_en.old_vh_rem:
                        old_en_vh.difference_update(delta_en.old_vh_rem)
                    if delta_en.old_vh_add:
                        old_en_vh.update(delta_en.old_vh_add)
                    old_vh = old_chs_vh | old_en_vh
                old_reader = sources_timeline.narrow_reader(old_snap.primary_reader, _EXCEL_PATHS)
                requests.append(
                    (
                        channel,
                        old_reader,
                        old_code,
                        new_code,
                        snap_data,
                        old_vh,
                        {"CHS": set(delta_chs.changed_keys), "EN": set(delta_en.changed_keys)},
                        {"CHS": delta_chs.old_overrides, "EN": delta_en.old_overrides},
                        {"CHS": delta_chs.new_overrides, "EN": delta_en.new_overrides},
                    )
                )
                launched_diffs.add(channel)
            if requests:
                _submit_diff_channels(requests)

        def _drain_chs() -> None:
            nonlocal chs_next
            cur_idx = chs_next
            chunk_data = load_msgpack(
                chs_ready.pop(cur_idx), text_aggregator.ChunkAggregationData, unlink=True
            )
            chs_agg.merge_chunk(chunk_data)
            del chunk_data
            chs_next += len(chs_tail_group) if cur_idx == chs_tail_merged_idx else 1

        def _should_wait_for_en() -> bool:
            if en_final_future is not None or en_final_path is not None:
                return False
            en_pending_count = sum(
                1
                for fut in pending
                if (fut in chunk_meta and chunk_meta[fut][0] == "EN")
                or (fut in str_meta and str_meta[fut].isdigit())
            )
            return en_pending_count <= 2 and (
                len(sub_futures) == len(sub_groups) or en_pending_count == 1
            )

        while pending:
            timeout = 0.0 if (chs_next in chs_ready and not _should_wait_for_en()) else None
            for fut in wait(pending, timeout=timeout, return_when=FIRST_COMPLETED).done:
                pending.discard(fut)
                if fut in chunk_meta:
                    loc, idx = chunk_meta[fut]
                    out_path, chunk_versions, base_dumped, rel_dumped, beta_dumped = fut.result()
                    if base_dumped:
                        base_ready.add(loc)
                    if rel_dumped:
                        delta_ready["REL"].add(loc)
                    if beta_dumped:
                        delta_ready["BETA"].add(loc)
                    if loc == "CHS":
                        chs_ready[idx] = out_path
                    else:
                        en_ready[idx], en_versions[idx] = out_path, chunk_versions
                else:
                    tag, out_path = str_meta[fut], fut.result()
                    if tag == "DUAL_EX":
                        excel_remaining["REL"] -= 1
                        excel_remaining["BETA"] -= 1
                        rel_part, beta_part = load_msgpack(
                            out_path,
                            tuple[
                                dict[str, text_excel.ExcelSnapshotFileData],
                                dict[str, text_excel.ExcelSnapshotFileData],
                            ],
                            unlink=True,
                        )
                        rel_excel.update(rel_part)
                        assert beta_excel is not None
                        beta_excel.update(beta_part)
                    elif tag == "REL_EX":
                        excel_remaining["REL"] -= 1
                        rel_excel.update(
                            load_msgpack(
                                out_path, dict[str, text_excel.ExcelSnapshotFileData], unlink=True
                            )
                        )
                    elif tag == "BETA_EX":
                        excel_remaining["BETA"] -= 1
                        assert beta_excel is not None
                        beta_excel.update(
                            load_msgpack(
                                out_path, dict[str, text_excel.ExcelSnapshotFileData], unlink=True
                            )
                        )
                    elif tag == "CHS_TAIL":
                        chs_tail_merged_idx = chs_tail_group[0]
                        chs_ready[chs_tail_merged_idx] = out_path
                    else:
                        sub_done[int(tag)] = out_path
            if (
                chs_tail_group
                and not chs_tail_submitted
                and chs_next < chs_tail_group[0]
                and all(idx in chs_ready for idx in chs_tail_group)
            ):
                chs_tail_paths = [chs_ready.pop(idx) for idx in chs_tail_group]
                chs_tail_fut = executor.submit(
                    _run_merge_worker,
                    chs_tail_paths,
                    "CHS",
                    str(tmp_dir / "chs_tail.mp"),
                )
                chs_tail_submitted = True
                str_meta[chs_tail_fut] = "CHS_TAIL"
                pending.add(chs_tail_fut)
                all_futures.append(chs_tail_fut)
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
            if en_final_future is not None or en_final_path is not None or len(pending) < workers:
                _try_launch_early_diffs()
            if chs_next in chs_ready and not _should_wait_for_en():
                _drain_chs()
        _try_launch_early_diffs()
        while chs_next in chs_ready:
            _drain_chs()

        flat_en_versions = [ver for idx in range(en_chunk_count) for ver in en_versions[idx]]
        merged_versions = _merge_versions(chs_agg.version_presence(), flat_en_versions)
        chs_distinct_count = chs_agg.distinct_count
        chs_data = chs_agg.finalize(merged_versions=merged_versions, doc_id_offset=0)
        texts = ["", *(dt.text for dt in chs_data.distinct_texts)]
        chs_changelogs = build_changelogs(
            captured_snapshots=chs_data.captured_snapshots,
            latest_rel_code=chs_data.latest_rel_code,
            previous_rel_code=chs_data.previous_rel_code,
            latest_beta_code=chs_data.latest_beta_code,
            previous_beta_base_code=chs_data.previous_beta_base_code,
            distinct_text_by_doc_id=_ListDocTextMapping(texts),
            locales=("CHS",),
        )
        merged_excel = text_excel.merge_excel_snapshot_data(
            rel_excel,
            beta_excel,
            first_seen_codes=excel_first_seen,
            default_rel_code=chs_data.latest_rel_code or 0,
            default_beta_code=chs_data.latest_beta_code or 0,
        )
        diff_specs = _diff_specs_for(timeline, chs_data, rel_excel, beta_excel)
        unlaunched_specs = [spec for spec in diff_specs if spec[0] not in launched_diffs]
        chs_captured, base_code = chs_data.captured_snapshots, chs_data.latest_rel_code
        chs_base_vh: set[int] = set()
        chs_deltas: dict[Channel, _LocaleDelta] = {}
        if unlaunched_specs and base_code is not None and base_code in chs_captured:
            chs_base_docs = chs_captured[base_code].get(("CHS", "TextMap"), {})
            if "CHS" not in base_ready:
                dump_msgpack(
                    base_chs_path, {key: texts[doc_id] for key, doc_id in chs_base_docs.items()}
                )
            chs_base_vh = text_excel.build_valid_hash_ints(chs_base_docs.keys())
            for channel, _, old_code, new_code, _ in unlaunched_specs:
                old_docs = (
                    chs_base_docs
                    if old_code == base_code
                    else chs_captured.get(old_code, {}).get(("CHS", "TextMap"), {})
                )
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
        en_textmaps: dict[int, dict[str, int]] | None = None
        if unlaunched_specs:
            en_textmaps = text_aggregator.extract_chunk_textmaps(
                en_merged, merged_versions, capture_codes, chs_distinct_count
            )

            def _locale_docs(ver_code: int) -> dict[Locale, dict[str, int]]:
                assert en_textmaps is not None
                return {
                    "CHS": chs_captured.get(ver_code, {}).get(("CHS", "TextMap"), {}),
                    "EN": en_textmaps.get(ver_code, {}),
                }

            base_docs = _locale_docs(base_code) if base_code is not None else None
            base_valid_hashes: set[int] | None = None
            if base_docs is not None:
                base_valid_hashes = set(chs_base_vh)
                if en_only := base_docs["EN"].keys() - base_docs["CHS"].keys():
                    base_valid_hashes.update(text_excel.build_valid_hash_ints(en_only))
                if "CHS" not in base_ready and not Path(base_chs_path).exists():
                    dump_msgpack(
                        base_chs_path,
                        {key: texts[doc_id] for key, doc_id in base_docs["CHS"].items()},
                    )
                if "EN" not in base_ready:
                    dump_msgpack(
                        base_en_path,
                        {key: texts[doc_id] for key, doc_id in base_docs["EN"].items()},
                    )
            late_requests: list[
                tuple[
                    Channel,
                    SnapshotReader,
                    int,
                    int,
                    _ExcelSnapshotMap,
                    set[int],
                    dict[Locale, set[str]],
                    dict[Locale, dict[str, str]],
                    dict[Locale, dict[str, str]],
                ]
            ] = []
            for channel, old_src_reader, old_code, new_code, snap_data in unlaunched_specs:
                old_reader = sources_timeline.narrow_reader(old_src_reader, _EXCEL_PATHS)
                if base_docs is None or base_valid_hashes is None:
                    serial_specs.append((channel, old_reader, old_code, new_code, snap_data, None))
                    continue
                old_docs = base_docs if old_code == base_code else _locale_docs(old_code)
                new_docs = base_docs if new_code == base_code else _locale_docs(new_code)
                chs_delta = (
                    chs_deltas[channel]
                    if channel in chs_deltas
                    else _locale_deltas(base_docs["CHS"], old_docs["CHS"], new_docs["CHS"], texts)
                )
                en_delta = _locale_deltas(base_docs["EN"], old_docs["EN"], new_docs["EN"], texts)
                changed_keys: dict[Locale, set[str]] = {"CHS": chs_delta[0], "EN": en_delta[0]}
                old_overrides: dict[Locale, dict[str, str]] = {
                    "CHS": chs_delta[1],
                    "EN": en_delta[1],
                }
                new_overrides: dict[Locale, dict[str, str]] = {
                    "CHS": chs_delta[2],
                    "EN": en_delta[2],
                }
                old_vh = _derive_valid_hashes(base_valid_hashes, old_overrides, old_docs)
                late_requests.append(
                    (
                        channel,
                        old_reader,
                        old_code,
                        new_code,
                        snap_data,
                        old_vh,
                        changed_keys,
                        old_overrides,
                        new_overrides,
                    )
                )
            if late_requests:
                _submit_diff_channels(late_requests)
        en_data = text_aggregator.finalize_from_chunk(
            en_merged,
            merged_versions=merged_versions,
            doc_id_offset=chs_distinct_count,
            capture_version_codes=capture_codes,
            pre_textmaps=en_textmaps,
        )
        del en_merged
    return (
        chs_data,
        en_data,
        rel_excel,
        beta_excel,
        excel_first_seen,
        readable_titles,
        texts,
        chs_changelogs,
        merged_excel,
    )


def _run_serial(
    timeline: sources_timeline.SnapshotTimeline,
    field_mappings: tuple[schema_models.FieldMapping, schema_models.FieldMapping | None],
    substitutions: SubstitutionTable,
    capture_codes: set[int],
    serial_specs: list[_SerialDiff],
    preloaded_boot: Mapping[Channel, TextBootDataLike] | None = None,
) -> _StageOutput:
    latest_rel, latest_beta = timeline.latest_rel, timeline.latest_beta
    boot: dict[
        Channel,
        tuple[SnapshotReader, schema_models.FieldMapping, Mapping[Locale, Mapping[str, str]]],
    ] = {}
    manual_by_channel: dict[Channel, dict[Locale, dict[str, str]]] = {}
    valid_hashes_by_channel: dict[Channel, set[int]] = {}
    for channel, snapshot, mapping in zip(
        CHANNELS, (latest_rel, latest_beta), field_mappings, strict=True
    ):
        if snapshot and mapping:
            reader, version_label = snapshot.primary_reader, snapshot.version.label
            if preloaded_boot is not None and (pre := preloaded_boot.get(channel)) is not None:
                boot[channel] = (reader, mapping, pre.title_textmaps)
                manual_by_channel[channel] = {
                    loc: dict(pre.manual_textmap.get(loc, {})) for loc in LOCALES
                }
                valid_hashes_by_channel[channel] = set(pre.valid_hash_ints)
            else:
                raw_textmaps = {
                    loc: text_extractors.extract_textmap(reader, loc, version_label=version_label)
                    for loc in LOCALES
                }
                boot[channel] = (reader, mapping, raw_textmaps)
                manual_by_channel[channel] = text_metadata.extract_manual_textmap_for_snapshot(
                    reader, mapping, raw_textmaps
                )
                valid_hashes_by_channel[channel] = text_excel.build_valid_hash_ints(
                    raw_textmaps["CHS"].keys() | raw_textmaps["EN"].keys()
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
        _stream_into_aggregator(entries, loc, merged_manual[loc], substitutions, set())[0]
        for loc in LOCALES
    )
    merged_versions = _merge_versions(chs_agg.version_presence(), en_agg.version_presence())
    chs_data = chs_agg.finalize(
        merged_versions=merged_versions,
        doc_id_offset=0,
        capture_version_codes=capture_codes,
    )
    en_data = en_agg.finalize(
        merged_versions=merged_versions,
        doc_id_offset=len(chs_data.distinct_texts),
        capture_version_codes=capture_codes,
    )
    texts = [
        "",
        *(dt.text for dt in chs_data.distinct_texts),
        *(dt.text for dt in en_data.distinct_texts),
    ]
    serial_specs.extend(
        (*spec, None) for spec in _diff_specs_for(timeline, chs_data, rel_excel, beta_excel)
    )
    return (
        chs_data,
        en_data,
        rel_excel,
        beta_excel,
        excel_first_seen,
        readable_titles,
        texts,
        None,
        None,
    )


def run_text_pipeline(
    timeline: sources_timeline.SnapshotTimeline,
    *,
    substitutions: SubstitutionTable,
    schemas: str
    | Path
    | Mapping[int, schema_models.FieldMapping]
    | Mapping[str, schema_models.FieldMapping],
    max_workers: int | None = None,
    preloaded_boot: Mapping[Channel, TextBootDataLike] | None = None,
    executor: ProcessPoolExecutor | None = None,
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
        diff_futures: list[Future[str]] = []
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
                pool = (
                    executor
                    if executor is not None
                    else stack.enter_context(spawn_executor(workers))
                )
                (
                    chs_data,
                    en_data,
                    rel_excel,
                    beta_excel,
                    excel_first_seen,
                    readable_titles,
                    texts,
                    pre_chs_changelogs,
                    pre_merged_excel,
                ) = _run_parallel(
                    pool,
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
                    preloaded_boot=preloaded_boot,
                    warm_pool=executor is not None,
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
                    pre_chs_changelogs,
                    pre_merged_excel,
                ) = _run_serial(
                    timeline,
                    (rel_map, beta_map),
                    substitutions,
                    capture_codes,
                    serial_specs,
                    preloaded_boot=preloaded_boot,
                )

            with _suspend_gc():
                distinct_texts = chs_data.distinct_texts
                distinct_texts.extend(en_data.distinct_texts)
                text_records = chs_data.text_records
                text_records.extend(en_data.text_records)
                captured = dict(chs_data.captured_snapshots)
                for ver_code, pair_map in en_data.captured_snapshots.items():
                    captured.setdefault(ver_code, {}).update(pair_map)
                excel_files, excel_refs, excel_file_contents = (
                    pre_merged_excel
                    if pre_merged_excel is not None
                    else text_excel.merge_excel_snapshot_data(
                        rel_excel,
                        beta_excel,
                        first_seen_codes=excel_first_seen,
                        default_rel_code=chs_data.latest_rel_code or 0,
                        default_beta_code=chs_data.latest_beta_code or 0,
                    )
                )
                diffs_by_channel: dict[Channel, list[bundle_models.ExcelDiffRow]] = {
                    "REL": [],
                    "BETA": [],
                }
                for (
                    channel,
                    old_reader,
                    old_code,
                    new_code,
                    snap_data,
                    extra,
                ) in serial_specs:
                    s_old_vh, s_changed, s_candidates = extra or (None, None, None)
                    old_textmaps = _snapshot_textmaps(captured, old_code, texts)
                    new_textmaps = _snapshot_textmaps(captured, new_code, texts)
                    diffs_by_channel[channel].extend(
                        text_excel.build_excel_channel_diffs(
                            channel=channel,
                            old_reader=old_reader,
                            old_textmaps=old_textmaps,
                            new_textmaps=new_textmaps,
                            new_snapshot_data=snap_data,
                            old_valid_text_hashes=s_old_vh,
                            changed_textmap_keys=s_changed,
                            filenames_subset=s_candidates,
                        )
                    )
                if pre_chs_changelogs is not None:
                    en_changelogs = build_changelogs(
                        captured_snapshots=captured,
                        latest_rel_code=chs_data.latest_rel_code,
                        previous_rel_code=chs_data.previous_rel_code,
                        latest_beta_code=chs_data.latest_beta_code,
                        previous_beta_base_code=chs_data.previous_beta_base_code,
                        distinct_text_by_doc_id=_ListDocTextMapping(texts),
                        locales=("EN",),
                    )
                    chs_rel = [entry for entry in pre_chs_changelogs if entry.channel == "REL"]
                    chs_beta = [entry for entry in pre_chs_changelogs if entry.channel == "BETA"]
                    en_rel = [entry for entry in en_changelogs if entry.channel == "REL"]
                    en_beta = [entry for entry in en_changelogs if entry.channel == "BETA"]
                    changelog_entries = [*chs_rel, *en_rel, *chs_beta, *en_beta]
                else:
                    changelog_entries = build_changelogs(
                        captured_snapshots=captured,
                        latest_rel_code=chs_data.latest_rel_code,
                        previous_rel_code=chs_data.previous_rel_code,
                        latest_beta_code=chs_data.latest_beta_code,
                        previous_beta_base_code=chs_data.previous_beta_base_code,
                        distinct_text_by_doc_id=_ListDocTextMapping(texts),
                    )
                del texts, rel_excel, beta_excel
                for diff_fut in diff_futures:
                    for row in load_msgpack(
                        diff_fut.result(), list[bundle_models.ExcelDiffRow], unlink=True
                    ):
                        diffs_by_channel[row.channel].append(row)
                excel_diffs: list[bundle_models.ExcelDiffRow] = []
                for channel in CHANNELS:
                    rows = diffs_by_channel[channel]
                    rows.sort(key=lambda row: (row.filename, 0 if row.locale == "CHS" else 1))
                    excel_diffs.extend(rows)
        except BaseException:
            for fut in all_futures:
                fut.cancel()
            raise

    latest_rel_code, previous_rel_code, latest_beta_code = (
        chs_data.latest_rel_code,
        chs_data.previous_rel_code,
        chs_data.latest_beta_code,
    )
    eff_rel_tm_code = chs_data.effective_latest_rel.get("TextMap")
    eff_beta_tm_code = chs_data.effective_latest_beta.get("TextMap")
    latest_rel_doc_ids = (
        {loc: captured[eff_rel_tm_code].get((loc, "TextMap"), {}) for loc in LOCALES}
        if eff_rel_tm_code is not None and eff_rel_tm_code in captured
        else None
    )
    previous_rel_doc_ids = (
        {loc: captured[previous_rel_code].get((loc, "TextMap"), {}) for loc in LOCALES}
        if previous_rel_code is not None and previous_rel_code in captured
        else None
    )
    latest_beta_doc_ids = (
        {loc: captured[eff_beta_tm_code].get((loc, "TextMap"), {}) for loc in LOCALES}
        if eff_beta_tm_code is not None and eff_beta_tm_code in captured
        else None
    )
    latest_rel_subtitle_doc_ids: dict[Locale, dict[str, int]] | None = (
        {
            "CHS": chs_data.latest_rel_subtitles.get("CHS", {}),
            "EN": en_data.latest_rel_subtitles.get("EN", {}),
        }
        if latest_rel_code is not None
        else None
    )
    latest_beta_subtitle_doc_ids: dict[Locale, dict[str, int]] | None = (
        {
            "CHS": chs_data.latest_beta_subtitles.get("CHS", {}),
            "EN": en_data.latest_beta_subtitles.get("EN", {}),
        }
        if latest_beta_code is not None
        else None
    )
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
        latest_beta_code=latest_beta_code,
        previous_beta_base_code=chs_data.previous_beta_base_code,
        effective_latest_rel=chs_data.effective_latest_rel,
        effective_latest_beta=chs_data.effective_latest_beta,
        latest_rel_textmap_doc_ids=latest_rel_doc_ids,
        latest_rel_subtitle_doc_ids=latest_rel_subtitle_doc_ids,
        previous_rel_textmap_doc_ids=previous_rel_doc_ids,
        latest_beta_textmap_doc_ids=latest_beta_doc_ids,
        latest_beta_subtitle_doc_ids=latest_beta_subtitle_doc_ids,
    )
