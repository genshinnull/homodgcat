from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

import msgspec

from homodgcat.bundle import models as bundle_models
from homodgcat.core.types import LOCALES, TEXT_SOURCES, Locale, TextSource
from homodgcat.core.version import Version

type RawTextMapNormalizer = Callable[
    [Mapping[str, str]], tuple[list[tuple[str, str]], dict[str, str]]
]
_CODE_TO_SOURCE: tuple[TextSource, ...] = TEXT_SOURCES
_SOURCE_TO_CODE: dict[TextSource, int] = {src: idx for idx, src in enumerate(TEXT_SOURCES)}
_SOURCE_HAS_ATTRS: tuple[str, ...] = ("has_textmap", "has_readable", "has_subtitle")


class ChunkAggregationData(msgspec.Struct):
    locale: Locale
    versions: list[bundle_models.VersionRow]
    distinct_sources: bytes
    distinct_texts: list[str]
    distinct_rubies: dict[int, str]
    distinct_first_seen_codes: list[int]
    distinct_version_masks: list[int]
    record_sources: bytes
    record_doc_ids: list[int]
    record_keys: list[str]
    record_first_seen_codes: list[int]
    record_version_masks: list[int]
    version_cap: dict[int, dict[TextSource, dict[str, int]]]


class _DistinctState(msgspec.Struct, gc=False):
    doc_id: int
    locale: Locale
    src_code: int
    text: str
    ruby_json: str
    value_first_seen_code: int
    presence_mask: int = 0


class _RecordState(msgspec.Struct, gc=False):
    doc_id: int
    locale: Locale
    src_code: int
    text_key: str
    pair_first_seen_code: int
    presence_mask: int = 0


@dataclass(slots=True)
class SourceDeltaCache:
    prev_raw: dict[str, str]
    active: dict[str, tuple[_DistinctState, _RecordState, int]]
    prefix_or: list[int]


@dataclass(slots=True)
class AggregatedTextData:
    versions: list[bundle_models.VersionRow]
    distinct_texts: list[bundle_models.DistinctTextRow]
    text_records: list[bundle_models.TextRecordRow]
    captured_snapshots: dict[int, dict[tuple[Locale, TextSource], dict[str, int]]]
    latest_rel_code: int | None
    previous_rel_code: int | None
    latest_beta_code: int | None
    previous_beta_base_code: int | None
    effective_latest_rel: dict[TextSource, int | None]
    effective_latest_beta: dict[TextSource, int | None]
    latest_rel_subtitles: dict[Locale, dict[str, int]]
    latest_beta_subtitles: dict[Locale, dict[str, int]]


type _PresenceList = list[tuple[list[int], list[str]]]
type _CapturedMap = dict[int, dict[tuple[Locale, TextSource], dict[str, int]]]


def _apply_span(
    entry: tuple[_DistinctState, _RecordState, int], prefix_or: list[int], end_prefix: int
) -> None:
    if span := (end_prefix ^ prefix_or[entry[2]]):
        entry[0].presence_mask |= span
        entry[1].presence_mask |= span


def _format_mask(mask: int, present: tuple[list[int], list[str]], cache: dict[int, str]) -> str:
    if not mask:
        return ""
    if (cached := cache.get(mask)) is not None:
        return cached
    indices, labels = present
    parts: list[str] = []
    range_start = range_end = -1
    for pos, slot_idx in enumerate(indices):
        if (mask >> slot_idx) & 1:
            if range_start == -1:
                range_start = pos
            range_end = pos
        elif range_start != -1:
            parts.append(
                labels[range_start]
                if range_start == range_end
                else f"{labels[range_start]}-{labels[range_end]}"
            )
            range_start = -1
    if range_start != -1:
        parts.append(
            labels[range_start]
            if range_start == range_end
            else f"{labels[range_start]}-{labels[range_end]}"
        )
    formatted = cache[mask] = ", ".join(parts)
    return formatted


def extract_chunk_textmaps(
    chunk: ChunkAggregationData,
    versions: Sequence[bundle_models.VersionRow],
    capture_codes: set[int],
    doc_id_offset: int,
) -> dict[int, dict[str, int]]:
    extracted: dict[int, dict[str, int]] = {}
    needed: list[tuple[int, int, dict[str, int]]] = []
    for idx, version in enumerate(versions):
        if version.code not in capture_codes:
            continue
        if (existing := chunk.version_cap.get(version.code, {}).get("TextMap")) is not None:
            extracted[version.code] = (
                dict(existing)
                if doc_id_offset == 0
                else {key: doc_id + doc_id_offset for key, doc_id in existing.items()}
            )
        else:
            needed.append((version.code, 1 << idx, {}))
    if needed:
        capture_union = sum(bit for _, bit, _ in needed)
        capture_buckets = tuple((bit, bucket) for _, bit, bucket in needed)
        fast_four = (
            (
                capture_buckets[0][1],
                capture_buckets[1][1],
                capture_buckets[2][1],
                capture_buckets[3][1],
            )
            if len(capture_buckets) == 4
            else None
        )
        for src_code, doc_id, text_key, mask in zip(
            chunk.record_sources,
            chunk.record_doc_ids,
            chunk.record_keys,
            chunk.record_version_masks,
            strict=True,
        ):
            if src_code == 0 and (matched := mask & capture_union):
                global_doc_id = doc_id + doc_id_offset
                if fast_four is not None and matched == capture_union:
                    fast_four[0][text_key] = fast_four[1][text_key] = fast_four[2][
                        text_key
                    ] = fast_four[3][text_key] = global_doc_id
                else:
                    for bit, bucket in capture_buckets:
                        if matched & bit:
                            bucket[text_key] = global_doc_id
        extracted.update({ver_code: bucket for ver_code, _, bucket in needed if bucket})
    return extracted


def _compute_version_metadata(
    versions: Sequence[bundle_models.VersionRow],
) -> tuple[
    int | None,
    int | None,
    int | None,
    int | None,
    int,
    dict[TextSource, int | None],
    dict[TextSource, int | None],
    list[int],
    list[int],
    _PresenceList,
    _PresenceList,
]:
    rel_indexed = [(idx, ver) for idx, ver in enumerate(versions) if ver.channel == "REL"]
    beta_indexed = [(idx, ver) for idx, ver in enumerate(versions) if ver.channel == "BETA"]
    latest_rel = rel_indexed[-1][1] if rel_indexed else None
    latest_beta = beta_indexed[-1][1] if beta_indexed else None
    latest_rel_code = latest_rel.code if latest_rel else None
    previous_rel_code = rel_indexed[-2][1].code if len(rel_indexed) >= 2 else None
    latest_beta_code = latest_beta.code if latest_beta else None
    previous_beta_base_code = (
        beta_indexed[-2][1].code
        if len(beta_indexed) >= 2
        else (latest_rel_code if latest_beta else None)
    )
    rel_all_mask = sum(1 << idx for idx, _ in rel_indexed)
    effective_latest_rel: dict[TextSource, int | None] = {}
    effective_latest_beta: dict[TextSource, int | None] = {}
    latest_rel_bits: list[int] = []
    latest_beta_bits: list[int] = []
    rel_presence: _PresenceList = []
    all_presence: _PresenceList = []
    for src_code, src in enumerate(TEXT_SOURCES):
        has_attr = _SOURCE_HAS_ATTRS[src_code]
        eff_rel, eff_rel_bit = next(
            ((ver.code, 1 << idx) for idx, ver in reversed(rel_indexed) if getattr(ver, has_attr)),
            (None, 0),
        )
        effective_latest_rel[src] = eff_rel
        latest_rel_bits.append(eff_rel_bit)
        effective_latest_beta[src], beta_bit = (
            (None, 0)
            if latest_beta is None
            else next(
                (
                    (ver.code, 1 << idx)
                    for idx, ver in reversed(beta_indexed)
                    if getattr(ver, has_attr)
                ),
                (eff_rel, eff_rel_bit),
            )
        )
        latest_beta_bits.append(beta_bit)
        all_indices = [idx for idx, ver in enumerate(versions) if getattr(ver, has_attr)]
        rel_indices = [idx for idx in all_indices if versions[idx].channel == "REL"]
        all_presence.append((all_indices, [versions[idx].label for idx in all_indices]))
        rel_presence.append((rel_indices, [versions[idx].label for idx in rel_indices]))
    return (
        latest_rel_code,
        previous_rel_code,
        latest_beta_code,
        previous_beta_base_code,
        rel_all_mask,
        effective_latest_rel,
        effective_latest_beta,
        latest_rel_bits,
        latest_beta_bits,
        rel_presence,
        all_presence,
    )


def _finalize_from_chunk(
    chunk: ChunkAggregationData,
    *,
    merged_versions: Sequence[bundle_models.VersionRow],
    doc_id_offset: int = 0,
    capture_version_codes: Iterable[int] = (),
    pre_textmaps: Mapping[int, dict[str, int]] | None = None,
    captured_override: _CapturedMap | None = None,
    locales: tuple[Locale, ...] | None = None,
    distinct_locales: list[Locale] | None = None,
    record_locales: list[Locale] | None = None,
) -> AggregatedTextData:
    versions = list(merged_versions)
    active_locales = locales if locales is not None else (chunk.locale,)
    captured_in: _CapturedMap = (
        captured_override
        if captured_override is not None
        else {
            ver_code: {(chunk.locale, src): key_docs for src, key_docs in src_map.items()}
            for ver_code, src_map in chunk.version_cap.items()
        }
    )
    capture_codes = set(capture_version_codes)
    (
        latest_rel_code,
        previous_rel_code,
        latest_beta_code,
        previous_beta_base_code,
        rel_all_mask,
        effective_latest_rel,
        effective_latest_beta,
        latest_rel_bits,
        latest_beta_bits,
        rel_presence,
        all_presence,
    ) = _compute_version_metadata(versions)

    is_single_locale = len(active_locales) == 1
    single_locale = active_locales[0]
    code_to_source = _CODE_TO_SOURCE
    has_rubies = bool(chunk.distinct_rubies)
    ruby_get = chunk.distinct_rubies.get
    distinct_cls, record_cls = bundle_models.DistinctTextRow, bundle_models.TextRecordRow
    flag_cache: list[dict[int, tuple[TextSource, bool, bool, bool]]] = [{}, {}, {}]
    distinct_rows: list[bundle_models.DistinctTextRow] = []
    record_rows: list[bundle_models.TextRecordRow] = []
    append_distinct, append_record = distinct_rows.append, record_rows.append
    if is_single_locale and distinct_locales is None:
        tm_flag_cache = flag_cache[0]
        tm_flag_get = tm_flag_cache.get
        tm_rel_bit = latest_rel_bits[0]
        tm_beta_bit = latest_beta_bits[0]
        if not has_rubies:
            for doc_id, src_code, text, first_seen_code, mask in zip(
                itertools.count(doc_id_offset + 1),
                chunk.distinct_sources,
                chunk.distinct_texts,
                chunk.distinct_first_seen_codes,
                chunk.distinct_version_masks,
                strict=False,
            ):
                if src_code == 0:
                    if (flags := tm_flag_get(mask)) is None:
                        flags = tm_flag_cache[mask] = (
                            "TextMap",
                            bool(mask & tm_rel_bit),
                            bool(mask & tm_beta_bit),
                            bool(mask & rel_all_mask),
                        )
                elif (flags := flag_cache[src_code].get(mask)) is None:
                    flags = flag_cache[src_code][mask] = (
                        code_to_source[src_code],
                        bool(mask & latest_rel_bits[src_code]),
                        bool(mask & latest_beta_bits[src_code]),
                        bool(mask & rel_all_mask),
                    )
                append_distinct(
                    distinct_cls(
                        doc_id=doc_id,
                        locale=single_locale,
                        text_source=flags[0],
                        text=text,
                        ruby_json="",
                        value_first_seen_code=first_seen_code,
                        in_latest_rel=flags[1],
                        in_latest_beta=flags[2],
                        has_rel=flags[3],
                    )
                )
        else:
            for idx, src_code, text, first_seen_code, mask in zip(
                itertools.count(),
                chunk.distinct_sources,
                chunk.distinct_texts,
                chunk.distinct_first_seen_codes,
                chunk.distinct_version_masks,
                strict=False,
            ):
                if src_code == 0:
                    if (flags := tm_flag_get(mask)) is None:
                        flags = tm_flag_cache[mask] = (
                            "TextMap",
                            bool(mask & tm_rel_bit),
                            bool(mask & tm_beta_bit),
                            bool(mask & rel_all_mask),
                        )
                elif (flags := flag_cache[src_code].get(mask)) is None:
                    flags = flag_cache[src_code][mask] = (
                        code_to_source[src_code],
                        bool(mask & latest_rel_bits[src_code]),
                        bool(mask & latest_beta_bits[src_code]),
                        bool(mask & rel_all_mask),
                    )
                append_distinct(
                    distinct_cls(
                        doc_id=doc_id_offset + idx + 1,
                        locale=single_locale,
                        text_source=flags[0],
                        text=text,
                        ruby_json=ruby_get(idx, ""),
                        value_first_seen_code=first_seen_code,
                        in_latest_rel=flags[1],
                        in_latest_beta=flags[2],
                        has_rel=flags[3],
                    )
                )
    else:
        distinct_locale_iter: Iterable[Locale] = (
            distinct_locales if distinct_locales is not None else itertools.repeat(single_locale)
        )
        for idx, (src_code, text, first_seen_code, mask, distinct_locale) in enumerate(
            zip(
                chunk.distinct_sources,
                chunk.distinct_texts,
                chunk.distinct_first_seen_codes,
                chunk.distinct_version_masks,
                distinct_locale_iter,
                strict=False,
            )
        ):
            if (flags := flag_cache[src_code].get(mask)) is None:
                flags = flag_cache[src_code][mask] = (
                    code_to_source[src_code],
                    bool(mask & latest_rel_bits[src_code]),
                    bool(mask & latest_beta_bits[src_code]),
                    bool(mask & rel_all_mask),
                )
            append_distinct(
                distinct_cls(
                    doc_id=doc_id_offset + idx + 1,
                    locale=distinct_locale,
                    text_source=flags[0],
                    text=text,
                    ruby_json=ruby_get(idx, "") if has_rubies else "",
                    value_first_seen_code=first_seen_code,
                    in_latest_rel=flags[1],
                    in_latest_beta=flags[2],
                    has_rel=flags[3],
                )
            )

    bucket_count = 3 if is_single_locale else 6
    capture_records = [
        (ver.code, 1 << idx, tuple(dict[str, int]() for _ in range(bucket_count)))
        for idx, ver in enumerate(versions)
        if ver.code in capture_codes and ver.code not in captured_in
    ]
    capture_union = sum(bit for _, bit, _ in capture_records)
    capture_buckets = tuple((bit, buckets) for _, bit, buckets in capture_records)
    fast_four_textmaps = (
        (
            capture_buckets[0][1][0],
            capture_buckets[1][1][0],
            capture_buckets[2][1][0],
            capture_buckets[3][1][0],
        )
        if is_single_locale and len(capture_buckets) == 4 and pre_textmaps is None
        else None
    )
    skip_textmap_capture = pre_textmaps is not None
    rel_span_cache: list[dict[int, str]] = [{}, {}, {}]
    all_span_cache: list[dict[int, str]] = [{}, {}, {}]
    latest_rel_subtitles: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    latest_beta_subtitles: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
    if is_single_locale and record_locales is None:
        single_meta_cache: list[
            dict[
                int,
                tuple[TextSource, str, str, bool, bool, bool, bool, tuple[dict[str, int], ...]],
            ]
        ] = [{}, {}, {}]
        tm_meta_cache = single_meta_cache[0]
        tm_meta_get = tm_meta_cache.get
        tm_rel_bit = latest_rel_bits[0]
        tm_beta_bit = latest_beta_bits[0]
        rel_sub_bucket = latest_rel_subtitles[single_locale]
        beta_sub_bucket = latest_beta_subtitles[single_locale]
        has_fast_four = fast_four_textmaps is not None
        if fast_four_textmaps is not None:
            ft0, ft1, ft2, ft3 = fast_four_textmaps
        else:
            ft0 = ft1 = ft2 = ft3 = {}
        for src_code, doc_id, text_key, first_seen_code, mask in zip(
            chunk.record_sources,
            chunk.record_doc_ids,
            chunk.record_keys,
            chunk.record_first_seen_codes,
            chunk.record_version_masks,
            strict=True,
        ):
            if src_code == 0:
                if (meta := tm_meta_get(mask)) is None:
                    matched = 0 if skip_textmap_capture else (mask & capture_union)
                    cap_fast = has_fast_four and matched == capture_union
                    cap_targets = (
                        ()
                        if (not matched or cap_fast)
                        else tuple(buckets[0] for bit, buckets in capture_buckets if matched & bit)
                    )
                    meta = tm_meta_cache[mask] = (
                        "TextMap",
                        _format_mask(mask & rel_all_mask, rel_presence[0], rel_span_cache[0]),
                        _format_mask(mask, all_presence[0], all_span_cache[0]),
                        bool(mask & tm_rel_bit),
                        bool(mask & tm_beta_bit),
                        bool(mask & rel_all_mask),
                        cap_fast,
                        cap_targets,
                    )
            elif (meta := single_meta_cache[src_code].get(mask)) is None:
                matched = mask & capture_union
                cap_targets = (
                    tuple(buckets[src_code] for bit, buckets in capture_buckets if matched & bit)
                    if matched
                    else ()
                )
                meta = single_meta_cache[src_code][mask] = (
                    code_to_source[src_code],
                    _format_mask(
                        mask & rel_all_mask, rel_presence[src_code], rel_span_cache[src_code]
                    ),
                    _format_mask(mask, all_presence[src_code], all_span_cache[src_code]),
                    bool(mask & latest_rel_bits[src_code]),
                    bool(mask & latest_beta_bits[src_code]),
                    bool(mask & rel_all_mask),
                    False,
                    cap_targets,
                )
            src_str, sr, sa, in_rel, in_beta, has_rel, cap_fast, cap_targets = meta
            global_doc_id = doc_id + doc_id_offset if doc_id_offset else doc_id
            append_record(
                record_cls(
                    doc_id=global_doc_id,
                    locale=single_locale,
                    text_source=src_str,
                    text_key=text_key,
                    pair_first_seen_code=first_seen_code,
                    spans_rel=sr,
                    spans_all=sa,
                    in_latest_rel=in_rel,
                    in_latest_beta=in_beta,
                    has_rel=has_rel,
                )
            )
            if src_code == 2:
                if in_rel:
                    rel_sub_bucket[text_key] = global_doc_id
                if in_beta:
                    beta_sub_bucket[text_key] = global_doc_id
            if cap_fast:
                ft0[text_key] = ft1[text_key] = ft2[text_key] = ft3[text_key] = global_doc_id
            elif cap_targets:
                for bucket in cap_targets:
                    bucket[text_key] = global_doc_id
    else:
        meta_cache: list[dict[int, tuple[str, str, bool, bool, bool]]] = [{}, {}, {}]
        record_locale_iter: Iterable[Locale] = (
            record_locales if record_locales is not None else itertools.repeat(single_locale)
        )
        for src_code, doc_id, text_key, first_seen_code, mask, record_locale in zip(
            chunk.record_sources,
            chunk.record_doc_ids,
            chunk.record_keys,
            chunk.record_first_seen_codes,
            chunk.record_version_masks,
            record_locale_iter,
            strict=False,
        ):
            if (meta := meta_cache[src_code].get(mask)) is None:
                meta = meta_cache[src_code][mask] = (
                    _format_mask(
                        mask & rel_all_mask, rel_presence[src_code], rel_span_cache[src_code]
                    ),
                    _format_mask(mask, all_presence[src_code], all_span_cache[src_code]),
                    bool(mask & latest_rel_bits[src_code]),
                    bool(mask & latest_beta_bits[src_code]),
                    bool(mask & rel_all_mask),
                )
            global_doc_id = doc_id + doc_id_offset
            append_record(
                record_cls(
                    doc_id=global_doc_id,
                    locale=record_locale,
                    text_source=code_to_source[src_code],
                    text_key=text_key,
                    pair_first_seen_code=first_seen_code,
                    spans_rel=meta[0],
                    spans_all=meta[1],
                    in_latest_rel=meta[2],
                    in_latest_beta=meta[3],
                    has_rel=meta[4],
                )
            )
            if src_code == 2:
                if meta[2]:
                    latest_rel_subtitles[record_locale][text_key] = global_doc_id
                if meta[3]:
                    latest_beta_subtitles[record_locale][text_key] = global_doc_id
            if (not skip_textmap_capture or src_code) and (matched := (mask & capture_union)):
                bucket_idx = (
                    src_code
                    if is_single_locale
                    else ((0 if record_locale == "CHS" else 3) + src_code)
                )
                for bit, buckets in capture_buckets:
                    if matched & bit:
                        buckets[bucket_idx][text_key] = global_doc_id

    captured_out: _CapturedMap = (
        dict(captured_in)
        if doc_id_offset == 0
        else {
            ver_code: {
                pair_key: {key: doc_id + doc_id_offset for key, doc_id in key_docs.items()}
                for pair_key, key_docs in pair_map.items()
            }
            for ver_code, pair_map in captured_in.items()
        }
    )
    for ver_code, _, buckets in capture_records:
        captured_out[ver_code] = (
            {
                (single_locale, code_to_source[src_code]): bucket
                for src_code, bucket in enumerate(buckets)
                if bucket
            }
            if is_single_locale
            else {
                (loc, code_to_source[src_code]): buckets[offset + src_code]
                for offset, loc in ((0, "CHS"), (3, "EN"))
                for src_code in range(3)
                if buckets[offset + src_code]
            }
        )
    if pre_textmaps is not None:
        for ver_code, textmap in pre_textmaps.items():
            if textmap:
                captured_out.setdefault(ver_code, {})[(single_locale, "TextMap")] = textmap
    return AggregatedTextData(
        versions,
        distinct_rows,
        record_rows,
        captured_out,
        latest_rel_code,
        previous_rel_code,
        latest_beta_code,
        previous_beta_base_code,
        effective_latest_rel,
        effective_latest_beta,
        latest_rel_subtitles,
        latest_beta_subtitles,
    )


def finalize_from_chunk(
    chunk: ChunkAggregationData,
    *,
    merged_versions: Sequence[bundle_models.VersionRow],
    doc_id_offset: int = 0,
    capture_version_codes: Iterable[int] = (),
    pre_textmaps: Mapping[int, dict[str, int]] | None = None,
) -> AggregatedTextData:
    return _finalize_from_chunk(
        chunk,
        merged_versions=merged_versions,
        doc_id_offset=doc_id_offset,
        capture_version_codes=capture_version_codes,
        pre_textmaps=pre_textmaps,
    )


class TextAggregator:
    def __init__(
        self, *, capture_version_codes: Iterable[int] = (), locales: tuple[Locale, ...] = LOCALES
    ) -> None:
        self._capture_codes, self._locales = set(capture_version_codes), locales
        self._captured_snapshots: _CapturedMap = {}
        self._versions: list[bundle_models.VersionRow] = []
        self._last_code: int | None = None
        partitions = [(loc, src) for loc in locales for src in TEXT_SOURCES]
        self._distinct_plain: dict[tuple[Locale, TextSource], dict[str, _DistinctState]] = {
            part: {} for part in partitions
        }
        self._distinct_ruby: dict[
            tuple[Locale, TextSource], dict[tuple[str, str], _DistinctState]
        ] = {part: {} for part in partitions}
        self._distinct_ordered: list[_DistinctState] = []
        self._records_by_doc: list[_RecordState | dict[str, _RecordState] | None] = [None]
        self._records_ordered: list[_RecordState] = []
        self._pending: dict[tuple[Locale, TextSource], SourceDeltaCache] = {}

    @property
    def distinct_count(self) -> int:
        return len(self._distinct_ordered)

    def version_presence(self) -> list[bundle_models.VersionRow]:
        return list(self._versions)

    def _flush_partition(self, key: tuple[Locale, TextSource]) -> None:
        if (state := self._pending.pop(key, None)) is None:
            return
        if state.active:
            prefix_or = state.prefix_or
            if len(prefix_or) > 2:
                end_prefix = prefix_or[-1]
                spans = [end_prefix ^ prefix for prefix in prefix_or]
                for distinct_state, record_state, start_pos in state.active.values():
                    if span := spans[start_pos]:
                        distinct_state.presence_mask |= span
                        record_state.presence_mask |= span
            state.active.clear()
        state.prev_raw, state.prefix_or = {}, [0]

    def _flush_all(self) -> None:
        for key in list(self._pending):
            self._flush_partition(key)

    def _begin_snapshot(
        self, version: Version, seq_idx: int | None, bit_idx: int | None
    ) -> tuple[int, int, int, bool]:
        code = version.code
        if self._last_code is not None and code <= self._last_code:
            raise ValueError(
                f"Snapshots must be streamed in strictly increasing chronological order; "
                f"got {version.label} ({code}) after {self._last_code}"
            )
        self._last_code, count = code, len(self._versions)
        return (
            code,
            1 << (count if bit_idx is None else bit_idx),
            count if seq_idx is None else seq_idx,
            code in self._capture_codes,
        )

    def _record_snapshot(
        self,
        version: Version,
        seq_idx: int,
        should_capture: bool,
        captured: dict[tuple[Locale, TextSource], dict[str, int]],
        has_source: Mapping[TextSource, bool],
    ) -> None:
        if should_capture:
            self._captured_snapshots[version.code] = captured
        self._versions.append(
            bundle_models.VersionRow(
                code=version.code,
                label=version.label,
                channel=version.channel,
                seq_idx=seq_idx,
                has_textmap=has_source["TextMap"],
                has_readable=has_source["Readable"],
                has_subtitle=has_source["Subtitle"],
            )
        )

    def _ingest_items(
        self,
        locale: Locale,
        text_source: TextSource,
        code: int,
        bit: int,
        items: Sequence[tuple[str, str]],
        rubies: Mapping[str, str],
        should_capture: bool,
        active_out: dict[str, tuple[_DistinctState, _RecordState, int]] | None = None,
        start_pos: int = 0,
    ) -> dict[str, int] | None:
        part_key = (locale, text_source)
        plain_index = self._distinct_plain[part_key]
        ruby_index = self._distinct_ruby[part_key]
        records_by_doc = self._records_by_doc
        distinct_ordered = self._distinct_ordered
        records_ordered = self._records_ordered
        src_code = _SOURCE_TO_CODE[text_source]
        has_rubies = bool(rubies)
        plain_get, ruby_get, rubies_get = plain_index.get, ruby_index.get, rubies.get
        append_distinct = distinct_ordered.append
        append_slot = records_by_doc.append
        append_record = records_ordered.append
        distinct_cls, record_cls, next_doc_id = (
            _DistinctState,
            _RecordState,
            len(distinct_ordered) + 1,
        )
        snap_docs: dict[str, int] | None = {} if should_capture else None
        if snap_docs is None and active_out is not None:
            if not has_rubies:
                for text_key, text in items:
                    if not text:
                        continue
                    if (distinct_state := plain_get(text)) is None:
                        doc_id = next_doc_id
                        next_doc_id += 1
                        distinct_state = distinct_cls(doc_id, locale, src_code, text, "", code, bit)
                        plain_index[text] = distinct_state
                        append_distinct(distinct_state)
                        record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                        append_slot(record_state)
                        append_record(record_state)
                    else:
                        distinct_state.presence_mask |= bit
                        doc_id = distinct_state.doc_id
                        slot = records_by_doc[doc_id]
                        if isinstance(slot, record_cls):
                            if slot.text_key == text_key:
                                record_state = slot
                                record_state.presence_mask |= bit
                            else:
                                record_state = record_cls(
                                    doc_id, locale, src_code, text_key, code, bit
                                )
                                records_by_doc[doc_id] = {
                                    slot.text_key: slot,
                                    text_key: record_state,
                                }
                                append_record(record_state)
                        elif slot is None:
                            record_state = records_by_doc[doc_id] = record_cls(
                                doc_id, locale, src_code, text_key, code, bit
                            )
                            append_record(record_state)
                        elif (record_state := slot.get(text_key)) is None:
                            record_state = slot[text_key] = record_cls(
                                doc_id, locale, src_code, text_key, code, bit
                            )
                            append_record(record_state)
                        else:
                            record_state.presence_mask |= bit
                    active_out[text_key] = (distinct_state, record_state, start_pos)
                return None
            for text_key, text in items:
                if not text:
                    continue
                if (ruby_json := rubies_get(text_key)) is None:
                    distinct_state = plain_get(text)
                    if distinct_state is None:
                        doc_id = next_doc_id
                        next_doc_id += 1
                        distinct_state = distinct_cls(doc_id, locale, src_code, text, "", code, bit)
                        plain_index[text] = distinct_state
                        append_distinct(distinct_state)
                        record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                        append_slot(record_state)
                        append_record(record_state)
                        active_out[text_key] = (distinct_state, record_state, start_pos)
                        continue
                else:
                    distinct_state = ruby_get((text, ruby_json))
                    if distinct_state is None:
                        doc_id = next_doc_id
                        next_doc_id += 1
                        distinct_state = distinct_cls(
                            doc_id, locale, src_code, text, ruby_json, code, bit
                        )
                        ruby_index[(text, ruby_json)] = distinct_state
                        append_distinct(distinct_state)
                        record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                        append_slot(record_state)
                        append_record(record_state)
                        active_out[text_key] = (distinct_state, record_state, start_pos)
                        continue
                distinct_state.presence_mask |= bit
                doc_id = distinct_state.doc_id
                slot = records_by_doc[doc_id]
                if isinstance(slot, record_cls):
                    if slot.text_key == text_key:
                        record_state = slot
                        record_state.presence_mask |= bit
                    else:
                        record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                        records_by_doc[doc_id] = {slot.text_key: slot, text_key: record_state}
                        append_record(record_state)
                elif slot is None:
                    record_state = records_by_doc[doc_id] = record_cls(
                        doc_id, locale, src_code, text_key, code, bit
                    )
                    append_record(record_state)
                elif (record_state := slot.get(text_key)) is None:
                    record_state = slot[text_key] = record_cls(
                        doc_id, locale, src_code, text_key, code, bit
                    )
                    append_record(record_state)
                else:
                    record_state.presence_mask |= bit
                active_out[text_key] = (distinct_state, record_state, start_pos)
            return None
        for text_key, text in items:
            if not text:
                continue
            ruby_json = rubies_get(text_key, "") if has_rubies else ""
            if (
                distinct_state := ruby_get((text, ruby_json)) if ruby_json else plain_get(text)
            ) is None:
                doc_id = next_doc_id
                next_doc_id += 1
                distinct_state = distinct_cls(doc_id, locale, src_code, text, ruby_json, code, bit)
                if ruby_json:
                    ruby_index[(text, ruby_json)] = distinct_state
                else:
                    plain_index[text] = distinct_state
                append_distinct(distinct_state)
                record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                append_slot(record_state)
                append_record(record_state)
            else:
                distinct_state.presence_mask |= bit
                doc_id = distinct_state.doc_id
                slot = records_by_doc[doc_id]
                if isinstance(slot, record_cls):
                    if slot.text_key == text_key:
                        record_state = slot
                        record_state.presence_mask |= bit
                    else:
                        record_state = record_cls(doc_id, locale, src_code, text_key, code, bit)
                        records_by_doc[doc_id] = {slot.text_key: slot, text_key: record_state}
                        append_record(record_state)
                elif slot is None:
                    record_state = records_by_doc[doc_id] = record_cls(
                        doc_id, locale, src_code, text_key, code, bit
                    )
                    append_record(record_state)
                elif (record_state := slot.get(text_key)) is None:
                    record_state = slot[text_key] = record_cls(
                        doc_id, locale, src_code, text_key, code, bit
                    )
                    append_record(record_state)
                else:
                    record_state.presence_mask |= bit
            if snap_docs is not None:
                snap_docs[text_key] = doc_id
            if active_out is not None:
                active_out[text_key] = (distinct_state, record_state, start_pos)
        return snap_docs

    def _ingest_pending(
        self,
        locale: Locale,
        text_source: TextSource,
        code: int,
        bit: int,
        raw_map: Mapping[str, str],
        normalizer: RawTextMapNormalizer,
        should_capture: bool,
        captured: dict[tuple[Locale, TextSource], dict[str, int]],
    ) -> tuple[SourceDeltaCache, bool]:
        part_key = (locale, text_source)
        if (state := self._pending.get(part_key)) is None:
            state = self._pending[part_key] = SourceDeltaCache({}, {}, [0])
        prefix_or, active = state.prefix_or, state.active
        end_prefix = prefix_or[-1]
        prefix_or.append(end_prefix | bit)
        next_start = len(prefix_or) - 1
        if not raw_map:
            for entry in active.values():
                _apply_span(entry, prefix_or, end_prefix)
            active.clear()
            state.prev_raw = {}
            return state, False
        raw_dict = raw_map if isinstance(raw_map, dict) else dict(raw_map)
        prev_raw = state.prev_raw
        if not prev_raw:
            changed = {key: value for key, value in raw_dict.items() if value}
        else:
            active_pop, prev_get = active.pop, prev_raw.get
            changed = {}
            n_new = 0
            for key, value in raw_dict.items():
                if (prev_val := prev_get(key)) != value:
                    if prev_val is None:
                        n_new += 1
                    elif (entry := active_pop(key, None)) is not None:
                        _apply_span(entry, prefix_or, end_prefix)
                    if value:
                        changed[key] = value
            if len(prev_raw) - len(raw_dict) + n_new > 0:
                for key in prev_raw.keys() - raw_dict.keys():
                    if (entry := active_pop(key, None)) is not None:
                        _apply_span(entry, prefix_or, end_prefix)
        state.prev_raw = raw_dict
        if changed:
            items, rubies = normalizer(changed)
            if items:
                self._ingest_items(
                    locale, text_source, code, bit, items, rubies, False, active, next_start
                )
        if should_capture and active:
            captured[part_key] = {key: entry[0].doc_id for key, entry in active.items()}
        return state, bool(active)

    def _ingest_textmap_delta(
        self,
        locale: Locale,
        code: int,
        bit: int,
        is_delta: bool,
        removed_keys: set[str],
        changed_or_full_raw: Mapping[str, str],
        normalizer: RawTextMapNormalizer,
        should_capture: bool,
        captured: dict[tuple[Locale, TextSource], dict[str, int]],
    ) -> tuple[SourceDeltaCache, bool]:
        part_key: tuple[Locale, TextSource] = (locale, "TextMap")
        if (state := self._pending.get(part_key)) is None:
            state = self._pending[part_key] = SourceDeltaCache({}, {}, [0])
        prefix_or, active = state.prefix_or, state.active
        end_prefix = prefix_or[-1]
        prefix_or.append(end_prefix | bit)
        next_start = len(prefix_or) - 1
        if not is_delta:
            if active:
                spans = [end_prefix ^ prefix for prefix in prefix_or]
                for distinct_state, record_state, start_pos in active.values():
                    if span := spans[start_pos]:
                        distinct_state.presence_mask |= span
                        record_state.presence_mask |= span
                active.clear()
        else:
            active_pop = active.pop
            for key in removed_keys:
                if (entry := active_pop(key, None)) is not None and (
                    span := (end_prefix ^ prefix_or[entry[2]])
                ):
                    entry[0].presence_mask |= span
                    entry[1].presence_mask |= span
            for key in changed_or_full_raw:
                if (entry := active_pop(key, None)) is not None and (
                    span := (end_prefix ^ prefix_or[entry[2]])
                ):
                    entry[0].presence_mask |= span
                    entry[1].presence_mask |= span
        if changed_or_full_raw:
            items, rubies = normalizer(changed_or_full_raw)
            if items:
                self._ingest_items(
                    locale, "TextMap", code, bit, items, rubies, False, active, next_start
                )
        if should_capture and active:
            captured[part_key] = {key: entry[0].doc_id for key, entry in active.items()}
        return state, bool(active)

    def active_textmap_texts(self, locale: Locale) -> dict[str, str]:
        if (state := self._pending.get((locale, "TextMap"))) is None:
            return {}
        return {key: entry[0].text for key, entry in state.active.items()}

    def active_textmap_texts_for_keys(self, locale: Locale, keys: Iterable[str]) -> dict[str, str]:
        if (state := self._pending.get((locale, "TextMap"))) is None:
            return {}
        active_get = state.active.get
        return {key: entry[0].text for key in keys if (entry := active_get(key)) is not None}

    def add_locale_snapshot_with_textmap_delta(
        self,
        *,
        version: Version,
        seq_idx: int,
        bit_idx: int,
        locale: Locale,
        is_delta: bool,
        removed_textmap_keys: set[str],
        changed_or_full_textmap: Mapping[str, str],
        normalize_textmap: RawTextMapNormalizer,
        raw_readable: Mapping[str, str] | None = None,
        raw_subtitle: Mapping[str, str] | None = None,
    ) -> SourceDeltaCache:
        code, bit, resolved_seq_idx, should_capture = self._begin_snapshot(
            version, seq_idx, bit_idx
        )
        captured_map: dict[tuple[Locale, TextSource], dict[str, int]] = {}
        has_source = dict.fromkeys(TEXT_SOURCES, False)
        textmap_state, has_source["TextMap"] = self._ingest_textmap_delta(
            locale,
            code,
            bit,
            is_delta,
            removed_textmap_keys,
            changed_or_full_textmap,
            normalize_textmap,
            should_capture,
            captured_map,
        )
        for text_source, raw_source in zip(
            TEXT_SOURCES[1:],
            (raw_readable, raw_subtitle),
            strict=True,
        ):
            if raw_source is not None:
                _, has_source[text_source] = self._ingest_pending(
                    locale,
                    text_source,
                    code,
                    bit,
                    raw_source,
                    normalize_textmap,
                    should_capture,
                    captured_map,
                )
        self._record_snapshot(version, resolved_seq_idx, should_capture, captured_map, has_source)
        return textmap_state

    def add_locale_snapshot_with_raw_textmap(
        self,
        *,
        version: Version,
        seq_idx: int,
        bit_idx: int,
        locale: Locale,
        raw_textmap: Mapping[str, str],
        prev_textmap_cache: SourceDeltaCache | None,
        normalize_textmap: RawTextMapNormalizer,
        raw_readable: Mapping[str, str] | None = None,
        raw_subtitle: Mapping[str, str] | None = None,
    ) -> SourceDeltaCache:
        if prev_textmap_cache is None:
            self._flush_partition((locale, "TextMap"))
        code, bit, resolved_seq_idx, should_capture = self._begin_snapshot(
            version, seq_idx, bit_idx
        )
        captured_map: dict[tuple[Locale, TextSource], dict[str, int]] = {}
        has_source = dict.fromkeys(TEXT_SOURCES, False)
        textmap_state, has_source["TextMap"] = self._ingest_pending(
            locale,
            "TextMap",
            code,
            bit,
            raw_textmap,
            normalize_textmap,
            should_capture,
            captured_map,
        )
        for text_source, raw_source in zip(
            TEXT_SOURCES[1:],
            (raw_readable, raw_subtitle),
            strict=True,
        ):
            if raw_source is not None:
                _, has_source[text_source] = self._ingest_pending(
                    locale,
                    text_source,
                    code,
                    bit,
                    raw_source,
                    normalize_textmap,
                    should_capture,
                    captured_map,
                )
        self._record_snapshot(version, resolved_seq_idx, should_capture, captured_map, has_source)
        return textmap_state

    def export_chunk(self, locale: Locale) -> ChunkAggregationData:
        self._flush_all()
        self._distinct_plain.clear()
        self._distinct_ruby.clear()
        self._records_by_doc.clear()
        distinct_ordered, records_ordered = self._distinct_ordered, self._records_ordered
        distinct_cols = (
            bytes(item.src_code for item in distinct_ordered),
            [item.text for item in distinct_ordered],
            {idx: item.ruby_json for idx, item in enumerate(distinct_ordered) if item.ruby_json},
            [item.value_first_seen_code for item in distinct_ordered],
            [item.presence_mask for item in distinct_ordered],
        )
        distinct_ordered.clear()
        record_cols = (
            bytes(item.src_code for item in records_ordered),
            [item.doc_id for item in records_ordered],
            [item.text_key for item in records_ordered],
            [item.pair_first_seen_code for item in records_ordered],
            [item.presence_mask for item in records_ordered],
        )
        records_ordered.clear()
        version_cap = {
            ver_code: {src: key_docs for (_, src), key_docs in pair_map.items()}
            for ver_code, pair_map in self._captured_snapshots.items()
        }
        self._captured_snapshots.clear()
        return ChunkAggregationData(
            locale, list(self._versions), *distinct_cols, *record_cols, version_cap
        )

    def merge_chunk(self, chunk: ChunkAggregationData) -> None:
        self._flush_all()
        locale = chunk.locale
        for version in chunk.versions:
            if self._last_code is not None and version.code <= self._last_code:
                raise ValueError(
                    f"Chunks must be merged in strictly increasing chronological order; "
                    f"got {version.label} ({version.code}) after {self._last_code}"
                )
            self._last_code = version.code
            self._versions.append(version)

        distinct_ordered = self._distinct_ordered
        records_ordered = self._records_ordered
        records_by_doc = self._records_by_doc
        plain_by_code = [self._distinct_plain[(locale, src)] for src in TEXT_SOURCES]
        ruby_by_code = [self._distinct_ruby[(locale, src)] for src in TEXT_SOURCES]
        textmap_plain, textmap_plain_get = plain_by_code[0], plain_by_code[0].get
        has_rubies, ruby_get = bool(chunk.distinct_rubies), chunk.distinct_rubies.get
        append_distinct = distinct_ordered.append
        append_record = records_ordered.append
        append_slot = records_by_doc.append
        distinct_cls, record_cls = _DistinctState, _RecordState
        is_first_chunk = not distinct_ordered and not records_ordered
        distinct_iter = zip(
            chunk.distinct_sources,
            chunk.distinct_texts,
            chunk.distinct_first_seen_codes,
            chunk.distinct_version_masks,
            strict=True,
        )
        if is_first_chunk:
            if not has_rubies:
                for idx, (src_code, text, first_seen_code, mask) in enumerate(distinct_iter):
                    distinct_state = distinct_cls(
                        idx + 1, locale, src_code, text, "", first_seen_code, mask
                    )
                    (textmap_plain if src_code == 0 else plain_by_code[src_code])[text] = (
                        distinct_state
                    )
                    append_distinct(distinct_state)
            else:
                for idx, (src_code, text, first_seen_code, mask) in enumerate(distinct_iter):
                    ruby_json = ruby_get(idx, "")
                    distinct_state = distinct_cls(
                        idx + 1, locale, src_code, text, ruby_json, first_seen_code, mask
                    )
                    if ruby_json:
                        ruby_by_code[src_code][(text, ruby_json)] = distinct_state
                    else:
                        (textmap_plain if src_code == 0 else plain_by_code[src_code])[text] = (
                            distinct_state
                        )
                    append_distinct(distinct_state)
            records_by_doc.extend([None] * len(chunk.distinct_texts))
            doc_id_map: list[int] = []
        else:
            doc_id_map = [0] * (len(chunk.distinct_texts) + 1)
            next_doc_id = len(distinct_ordered) + 1
            if not has_rubies:
                for idx, (src_code, text, first_seen_code, mask) in enumerate(distinct_iter):
                    distinct_state = (
                        textmap_plain_get(text)
                        if src_code == 0
                        else plain_by_code[src_code].get(text)
                    )
                    if distinct_state is None:
                        doc_id = next_doc_id
                        next_doc_id += 1
                        distinct_state = distinct_cls(
                            doc_id, locale, src_code, text, "", first_seen_code, mask
                        )
                        (textmap_plain if src_code == 0 else plain_by_code[src_code])[text] = (
                            distinct_state
                        )
                        append_distinct(distinct_state)
                        append_slot(None)
                    else:
                        distinct_state.presence_mask |= mask
                        doc_id = distinct_state.doc_id
                    doc_id_map[idx + 1] = doc_id
            else:
                for idx, (src_code, text, first_seen_code, mask) in enumerate(distinct_iter):
                    ruby_json = ruby_get(idx, "")
                    distinct_state = (
                        ruby_by_code[src_code].get((text, ruby_json))
                        if ruby_json
                        else (
                            textmap_plain_get(text)
                            if src_code == 0
                            else plain_by_code[src_code].get(text)
                        )
                    )
                    if distinct_state is None:
                        doc_id = next_doc_id
                        next_doc_id += 1
                        distinct_state = distinct_cls(
                            doc_id, locale, src_code, text, ruby_json, first_seen_code, mask
                        )
                        if ruby_json:
                            ruby_by_code[src_code][(text, ruby_json)] = distinct_state
                        else:
                            (textmap_plain if src_code == 0 else plain_by_code[src_code])[text] = (
                                distinct_state
                            )
                        append_distinct(distinct_state)
                        append_slot(None)
                    else:
                        distinct_state.presence_mask |= mask
                        doc_id = distinct_state.doc_id
                    doc_id_map[idx + 1] = doc_id

        _type = type
        for src_code, local_doc_id, text_key, first_seen_code, mask in zip(
            chunk.record_sources,
            chunk.record_doc_ids,
            chunk.record_keys,
            chunk.record_first_seen_codes,
            chunk.record_version_masks,
            strict=True,
        ):
            global_doc_id = local_doc_id if is_first_chunk else doc_id_map[local_doc_id]
            slot = records_by_doc[global_doc_id]
            if slot is None:
                record_state = records_by_doc[global_doc_id] = record_cls(
                    global_doc_id, locale, src_code, text_key, first_seen_code, mask
                )
                append_record(record_state)
            elif _type(slot) is record_cls:
                assert isinstance(slot, _RecordState)
                if slot.text_key == text_key:
                    slot.presence_mask |= mask
                else:
                    record_state = record_cls(
                        global_doc_id, locale, src_code, text_key, first_seen_code, mask
                    )
                    records_by_doc[global_doc_id] = {slot.text_key: slot, text_key: record_state}
                    append_record(record_state)
            else:
                assert isinstance(slot, dict)
                if (record_state := slot.get(text_key)) is None:
                    record_state = slot[text_key] = record_cls(
                        global_doc_id, locale, src_code, text_key, first_seen_code, mask
                    )
                    append_record(record_state)
                else:
                    record_state.presence_mask |= mask

        for ver_code, src_map in chunk.version_cap.items():
            version_bucket = self._captured_snapshots.setdefault(ver_code, {})
            for src, key_docs in src_map.items():
                version_bucket[(locale, src)] = (
                    dict(key_docs)
                    if is_first_chunk
                    else {key: doc_id_map[local_id] for key, local_id in key_docs.items()}
                )

    def finalize(
        self,
        *,
        merged_versions: Sequence[bundle_models.VersionRow] | None = None,
        doc_id_offset: int = 0,
        capture_version_codes: Iterable[int] | None = None,
    ) -> AggregatedTextData:
        self._flush_all()
        self._distinct_plain.clear()
        self._distinct_ruby.clear()
        self._records_by_doc.clear()
        versions = list(merged_versions) if merged_versions is not None else list(self._versions)
        captured_in = dict(self._captured_snapshots)
        self._captured_snapshots.clear()
        active_locales = self._locales
        is_single_locale = len(active_locales) == 1
        single_locale = active_locales[0]
        capture_codes = (
            set(capture_version_codes) if capture_version_codes is not None else self._capture_codes
        )
        (
            latest_rel_code,
            previous_rel_code,
            latest_beta_code,
            previous_beta_base_code,
            rel_all_mask,
            effective_latest_rel,
            effective_latest_beta,
            latest_rel_bits,
            latest_beta_bits,
            rel_presence,
            all_presence,
        ) = _compute_version_metadata(versions)

        code_to_source = _CODE_TO_SOURCE
        distinct_cls, record_cls = bundle_models.DistinctTextRow, bundle_models.TextRecordRow
        flag_cache: list[dict[int, tuple[bool, bool, bool]]] = [{}, {}, {}]
        tm_flag_cache = flag_cache[0]
        tm_flag_get = tm_flag_cache.get
        distinct_rows: list[bundle_models.DistinctTextRow] = []
        append_distinct = distinct_rows.append
        distinct_ordered = self._distinct_ordered
        for idx, item in enumerate(distinct_ordered):
            src_code = item.src_code
            mask = item.presence_mask
            if src_code == 0:
                if (flags := tm_flag_get(mask)) is None:
                    flags = tm_flag_cache[mask] = (
                        bool(mask & latest_rel_bits[0]),
                        bool(mask & latest_beta_bits[0]),
                        bool(mask & rel_all_mask),
                    )
            elif (flags := flag_cache[src_code].get(mask)) is None:
                flags = flag_cache[src_code][mask] = (
                    bool(mask & latest_rel_bits[src_code]),
                    bool(mask & latest_beta_bits[src_code]),
                    bool(mask & rel_all_mask),
                )
            append_distinct(
                distinct_cls(
                    doc_id=doc_id_offset + idx + 1,
                    locale=item.locale,
                    text_source=code_to_source[src_code],
                    text=item.text,
                    ruby_json=item.ruby_json,
                    value_first_seen_code=item.value_first_seen_code,
                    in_latest_rel=flags[0],
                    in_latest_beta=flags[1],
                    has_rel=flags[2],
                )
            )
        distinct_ordered.clear()

        bucket_count = 3 if is_single_locale else 6
        capture_records = [
            (ver.code, 1 << idx, tuple(dict[str, int]() for _ in range(bucket_count)))
            for idx, ver in enumerate(versions)
            if ver.code in capture_codes and ver.code not in captured_in
        ]
        capture_union = sum(bit for _, bit, _ in capture_records)
        capture_buckets = tuple((bit, buckets) for _, bit, buckets in capture_records)
        fast_four_textmaps = (
            (
                capture_buckets[0][1][0],
                capture_buckets[1][1][0],
                capture_buckets[2][1][0],
                capture_buckets[3][1][0],
            )
            if is_single_locale and len(capture_buckets) == 4
            else None
        )
        rel_span_cache: list[dict[int, str]] = [{}, {}, {}]
        all_span_cache: list[dict[int, str]] = [{}, {}, {}]
        meta_cache: list[dict[int, tuple[str, str, bool, bool, bool]]] = [{}, {}, {}]
        tm_meta_cache = meta_cache[0]
        tm_meta_get = tm_meta_cache.get
        latest_rel_subtitles: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
        latest_beta_subtitles: dict[Locale, dict[str, int]] = {"CHS": {}, "EN": {}}
        record_rows: list[bundle_models.TextRecordRow] = []
        append_record = record_rows.append
        records_ordered = self._records_ordered
        for rec in records_ordered:
            src_code = rec.src_code
            mask = rec.presence_mask
            if src_code == 0:
                if (meta := tm_meta_get(mask)) is None:
                    meta = tm_meta_cache[mask] = (
                        _format_mask(mask & rel_all_mask, rel_presence[0], rel_span_cache[0]),
                        _format_mask(mask, all_presence[0], all_span_cache[0]),
                        bool(mask & latest_rel_bits[0]),
                        bool(mask & latest_beta_bits[0]),
                        bool(mask & rel_all_mask),
                    )
            elif (meta := meta_cache[src_code].get(mask)) is None:
                meta = meta_cache[src_code][mask] = (
                    _format_mask(
                        mask & rel_all_mask, rel_presence[src_code], rel_span_cache[src_code]
                    ),
                    _format_mask(mask, all_presence[src_code], all_span_cache[src_code]),
                    bool(mask & latest_rel_bits[src_code]),
                    bool(mask & latest_beta_bits[src_code]),
                    bool(mask & rel_all_mask),
                )
            global_doc_id = rec.doc_id + doc_id_offset
            text_key = rec.text_key
            rec_locale = rec.locale
            append_record(
                record_cls(
                    doc_id=global_doc_id,
                    locale=rec_locale,
                    text_source=code_to_source[src_code],
                    text_key=text_key,
                    pair_first_seen_code=rec.pair_first_seen_code,
                    spans_rel=meta[0],
                    spans_all=meta[1],
                    in_latest_rel=meta[2],
                    in_latest_beta=meta[3],
                    has_rel=meta[4],
                )
            )
            if src_code == 2:
                if meta[2]:
                    latest_rel_subtitles[rec_locale][text_key] = global_doc_id
                if meta[3]:
                    latest_beta_subtitles[rec_locale][text_key] = global_doc_id
            if matched := (mask & capture_union):
                if fast_four_textmaps is not None and src_code == 0 and matched == capture_union:
                    fast_four_textmaps[0][text_key] = fast_four_textmaps[1][
                        text_key
                    ] = fast_four_textmaps[2][text_key] = fast_four_textmaps[3][text_key] = (
                        global_doc_id
                    )
                else:
                    bucket_idx = (
                        src_code
                        if is_single_locale
                        else ((0 if rec_locale == "CHS" else 3) + src_code)
                    )
                    for bit, buckets in capture_buckets:
                        if matched & bit:
                            buckets[bucket_idx][text_key] = global_doc_id
        records_ordered.clear()

        captured_out: _CapturedMap = (
            dict(captured_in)
            if doc_id_offset == 0
            else {
                ver_code: {
                    pair_key: {key: doc_id + doc_id_offset for key, doc_id in key_docs.items()}
                    for pair_key, key_docs in pair_map.items()
                }
                for ver_code, pair_map in captured_in.items()
            }
        )
        for ver_code, _, buckets in capture_records:
            captured_out[ver_code] = (
                {
                    (single_locale, code_to_source[src_code]): bucket
                    for src_code, bucket in enumerate(buckets)
                    if bucket
                }
                if is_single_locale
                else {
                    (loc, code_to_source[src_code]): buckets[offset + src_code]
                    for offset, loc in ((0, "CHS"), (3, "EN"))
                    for src_code in range(3)
                    if buckets[offset + src_code]
                }
            )
        return AggregatedTextData(
            versions,
            distinct_rows,
            record_rows,
            captured_out,
            latest_rel_code,
            previous_rel_code,
            latest_beta_code,
            previous_beta_base_code,
            effective_latest_rel,
            effective_latest_beta,
            latest_rel_subtitles,
            latest_beta_subtitles,
        )


class ChunkMerger:
    def __init__(self, *, locale: Locale, capture_version_codes: Iterable[int] = ()) -> None:
        self._locale = locale
        self._capture_codes = set(capture_version_codes)
        self._versions: list[bundle_models.VersionRow] = []
        self._last_code: int | None = None
        self._distinct_sources = bytearray()
        self._distinct_texts: list[str] = []
        self._distinct_rubies: dict[int, str] = {}
        self._distinct_first_seen: list[int] = []
        self._distinct_masks: list[int] = []
        self._record_sources = bytearray()
        self._record_doc_ids: list[int] = []
        self._record_keys: list[str] = []
        self._record_first_seen: list[int] = []
        self._record_masks: list[int] = []
        self._plain_by_code: list[dict[str, int]] = [{}, {}, {}]
        self._ruby_by_code: list[dict[tuple[str, str], int]] = [{}, {}, {}]
        self._rec_by_doc: list[int | dict[str, int] | None] = [None]
        self._version_cap: dict[int, dict[TextSource, dict[str, int]]] = {}

    @property
    def distinct_count(self) -> int:
        return len(self._distinct_texts)

    def version_presence(self) -> list[bundle_models.VersionRow]:
        return list(self._versions)

    def merge_chunk(self, chunk: ChunkAggregationData) -> None:
        for version in chunk.versions:
            if self._last_code is not None and version.code <= self._last_code:
                raise ValueError(
                    f"Chunks must be merged in strictly increasing chronological order; "
                    f"got {version.label} ({version.code}) after {self._last_code}"
                )
            self._last_code = version.code
            self._versions.append(version)

        if not chunk.distinct_texts and not chunk.record_keys:
            for ver_code, src_map in chunk.version_cap.items():
                self._version_cap.setdefault(ver_code, {}).update(
                    {src: dict(key_docs) for src, key_docs in src_map.items()}
                )
            return

        plain_by_code = self._plain_by_code
        ruby_by_code = self._ruby_by_code
        if not self._distinct_texts and not self._record_keys:
            d_src = self._distinct_sources = bytearray(chunk.distinct_sources)
            d_txt = self._distinct_texts = list(chunk.distinct_texts)
            d_rub = self._distinct_rubies = dict(chunk.distinct_rubies)
            self._distinct_first_seen = list(chunk.distinct_first_seen_codes)
            self._distinct_masks = list(chunk.distinct_version_masks)
            self._record_sources = bytearray(chunk.record_sources)
            r_did = self._record_doc_ids = list(chunk.record_doc_ids)
            r_key = self._record_keys = list(chunk.record_keys)
            self._record_first_seen = list(chunk.record_first_seen_codes)
            self._record_masks = list(chunk.record_version_masks)
            n_dt = len(d_txt)
            if not d_rub and d_src.count(0) == n_dt:
                plain_by_code[0] = dict(zip(d_txt, range(1, n_dt + 1), strict=True))
            elif not d_rub:
                tm_plain = plain_by_code[0]
                for did, sc, tx in zip(itertools.count(1), d_src, d_txt, strict=False):
                    (tm_plain if sc == 0 else plain_by_code[sc])[tx] = did
            else:
                tm_plain = plain_by_code[0]
                rub_get = d_rub.get
                for idx, sc, tx in zip(itertools.count(), d_src, d_txt, strict=False):
                    if (rj := rub_get(idx)) is not None:
                        ruby_by_code[sc][(tx, rj)] = idx + 1
                    else:
                        (tm_plain if sc == 0 else plain_by_code[sc])[tx] = idx + 1
            rec_by_doc: list[int | dict[str, int] | None] = [None] * (n_dt + 1)
            for rec_idx, did, tk in zip(itertools.count(), r_did, r_key, strict=False):
                slot = rec_by_doc[did]
                if slot is None:
                    rec_by_doc[did] = rec_idx
                elif isinstance(slot, int):
                    rec_by_doc[did] = {r_key[slot]: slot, tk: rec_idx}
                else:
                    slot[tk] = rec_idx
            self._rec_by_doc = rec_by_doc
            for ver_code, src_map in chunk.version_cap.items():
                self._version_cap.setdefault(ver_code, {}).update(
                    {src: dict(key_docs) for src, key_docs in src_map.items()}
                )
            return

        d_src = self._distinct_sources
        d_txt = self._distinct_texts
        d_rub = self._distinct_rubies
        d_fs = self._distinct_first_seen
        d_msk = self._distinct_masks
        r_src = self._record_sources
        r_did = self._record_doc_ids
        r_key = self._record_keys
        r_fs = self._record_first_seen
        r_msk = self._record_masks
        rec_by_doc = self._rec_by_doc
        tm_plain = plain_by_code[0]
        tm_plain_get = tm_plain.get
        d_src_append = d_src.append
        d_txt_append = d_txt.append
        d_fs_append = d_fs.append
        d_msk_append = d_msk.append
        rec_by_doc_append = rec_by_doc.append
        r_src_append = r_src.append
        r_did_append = r_did.append
        r_key_append = r_key.append
        r_fs_append = r_fs.append
        r_msk_append = r_msk.append
        doc_id_map: list[int] = [0]
        map_append = doc_id_map.append
        next_doc_id = len(d_txt) + 1
        if not chunk.distinct_rubies:
            for sc, tx, fs, msk in zip(
                chunk.distinct_sources,
                chunk.distinct_texts,
                chunk.distinct_first_seen_codes,
                chunk.distinct_version_masks,
                strict=True,
            ):
                did = tm_plain_get(tx) if sc == 0 else plain_by_code[sc].get(tx)
                if did is None:
                    did = next_doc_id
                    next_doc_id += 1
                    (tm_plain if sc == 0 else plain_by_code[sc])[tx] = did
                    d_src_append(sc)
                    d_txt_append(tx)
                    d_fs_append(fs)
                    d_msk_append(msk)
                    rec_by_doc_append(None)
                else:
                    d_msk[did - 1] |= msk
                map_append(did)
        else:
            rub_get = chunk.distinct_rubies.get
            for idx, sc, tx, fs, msk in zip(
                itertools.count(),
                chunk.distinct_sources,
                chunk.distinct_texts,
                chunk.distinct_first_seen_codes,
                chunk.distinct_version_masks,
                strict=False,
            ):
                if (rj := rub_get(idx)) is not None:
                    did = ruby_by_code[sc].get((tx, rj))
                    if did is None:
                        did = next_doc_id
                        next_doc_id += 1
                        ruby_by_code[sc][(tx, rj)] = did
                        d_src_append(sc)
                        d_txt_append(tx)
                        d_rub[did - 1] = rj
                        d_fs_append(fs)
                        d_msk_append(msk)
                        rec_by_doc_append(None)
                    else:
                        d_msk[did - 1] |= msk
                else:
                    did = tm_plain_get(tx) if sc == 0 else plain_by_code[sc].get(tx)
                    if did is None:
                        did = next_doc_id
                        next_doc_id += 1
                        (tm_plain if sc == 0 else plain_by_code[sc])[tx] = did
                        d_src_append(sc)
                        d_txt_append(tx)
                        d_fs_append(fs)
                        d_msk_append(msk)
                        rec_by_doc_append(None)
                    else:
                        d_msk[did - 1] |= msk
                map_append(did)

        next_rec = len(r_key)
        for sc, ldid, tk, fs, msk in zip(
            chunk.record_sources,
            chunk.record_doc_ids,
            chunk.record_keys,
            chunk.record_first_seen_codes,
            chunk.record_version_masks,
            strict=True,
        ):
            gdid = doc_id_map[ldid]
            slot = rec_by_doc[gdid]
            if isinstance(slot, int):
                if r_key[slot] == tk:
                    r_msk[slot] |= msk
                else:
                    rec_by_doc[gdid] = {r_key[slot]: slot, tk: next_rec}
                    next_rec += 1
                    r_src_append(sc)
                    r_did_append(gdid)
                    r_key_append(tk)
                    r_fs_append(fs)
                    r_msk_append(msk)
            elif slot is None:
                rec_by_doc[gdid] = next_rec
                next_rec += 1
                r_src_append(sc)
                r_did_append(gdid)
                r_key_append(tk)
                r_fs_append(fs)
                r_msk_append(msk)
            elif (rec_idx := slot.get(tk)) is None:
                slot[tk] = next_rec
                next_rec += 1
                r_src_append(sc)
                r_did_append(gdid)
                r_key_append(tk)
                r_fs_append(fs)
                r_msk_append(msk)
            else:
                r_msk[rec_idx] |= msk

        for ver_code, src_map in chunk.version_cap.items():
            ver_bucket = self._version_cap.setdefault(ver_code, {})
            for src, key_docs in src_map.items():
                ver_bucket[src] = {key: doc_id_map[local_id] for key, local_id in key_docs.items()}

    def export_chunk(self) -> ChunkAggregationData:
        self._plain_by_code.clear()
        self._ruby_by_code.clear()
        self._rec_by_doc.clear()
        chunk = ChunkAggregationData(
            self._locale,
            list(self._versions),
            bytes(self._distinct_sources),
            self._distinct_texts,
            self._distinct_rubies,
            self._distinct_first_seen,
            self._distinct_masks,
            bytes(self._record_sources),
            self._record_doc_ids,
            self._record_keys,
            self._record_first_seen,
            self._record_masks,
            self._version_cap,
        )
        self._distinct_sources = bytearray()
        self._distinct_texts = []
        self._distinct_rubies = {}
        self._distinct_first_seen = []
        self._distinct_masks = []
        self._record_sources = bytearray()
        self._record_doc_ids = []
        self._record_keys = []
        self._record_first_seen = []
        self._record_masks = []
        self._version_cap = {}
        return chunk

    def finalize(
        self,
        *,
        merged_versions: Sequence[bundle_models.VersionRow] | None = None,
        doc_id_offset: int = 0,
        capture_version_codes: Iterable[int] | None = None,
    ) -> AggregatedTextData:
        versions = list(merged_versions) if merged_versions is not None else list(self._versions)
        capture_codes = (
            capture_version_codes if capture_version_codes is not None else self._capture_codes
        )
        return _finalize_from_chunk(
            self.export_chunk(),
            merged_versions=versions,
            doc_id_offset=doc_id_offset,
            capture_version_codes=capture_codes,
        )
