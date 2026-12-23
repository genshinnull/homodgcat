from __future__ import annotations

import re
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Mapping, Sequence

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.models import LOCALE_TO_CODE, TEXT_SOURCE_TEXTMAP, Manifest
from homodgcat.core import excel_localize as exl
from homodgcat.core.diff import DiffDeleteBlock, DiffEqualBlock, DiffInsertBlock, DiffReplaceBlock
from homodgcat.core.tokenize import MAX_SEARCH_QUERY_CHARS
from homodgcat.core.types import (
    ChangeKind,
    Channel,
    ExcelChangeKind,
    ExcelSearchScope,
    Locale,
    is_ascii_int,
    normalize_excel_name,
)
from homodgcat.core.version import format_version
from homodgcat.query import _sql, _validation
from homodgcat.query import models as m
from homodgcat.query.autocomplete import AutocompleteService
from homodgcat.query.text import TextService

_MAX_RECORDS_PAGE_LIMIT = 100
_MIN_RAW_SEARCH_CHARS = 2
_DEFAULT_MAX_RAW_MATCHES = 1_000
_INDEX_SEGMENT_RE = re.compile(r"\[\d+\]")
_RECORD_INDEX_CACHE_MAX_ENTRIES = 32
_RECORD_INDEX_CACHE_MAX_BYTES = 64 * 1024 * 1024
_ESTIMATED_BYTES_PER_RECORD = 384
_ESTIMATED_BYTES_PER_LINE_HASH = 128


class _ExcelRecordIndex(msgspec.Struct, frozen=True, kw_only=True):
    raw_bytes: bytes
    estimated_bytes: int
    line_hashes: list[tuple[int, str]]
    total_lines: int
    total_records: int
    spans: list[tuple[int, int]]
    span_starts: list[int]
    byte_spans: list[tuple[int, int]]
    id_field: str | None
    record_ids: list[str | None]
    record_id_to_idx: dict[str, int]
    field_counts: list[int]
    localized_indices: list[int]


class _ExcelRecordIndexCache:
    __slots__ = ("_entries", "_lock", "_max_bytes", "_max_entries", "_total_bytes")

    def __init__(
        self,
        *,
        max_entries: int = _RECORD_INDEX_CACHE_MAX_ENTRIES,
        max_bytes: int = _RECORD_INDEX_CACHE_MAX_BYTES,
    ) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._entries: OrderedDict[tuple[Channel, str], _ExcelRecordIndex] = OrderedDict()
        self._total_bytes = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[Channel, str]) -> _ExcelRecordIndex | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, key: tuple[Channel, str], entry: _ExcelRecordIndex) -> None:
        entry_bytes = entry.estimated_bytes
        if entry_bytes > self._max_bytes:
            return
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._total_bytes -= existing.estimated_bytes
            self._entries[key] = entry
            self._total_bytes += entry_bytes
            while self._entries and (
                len(self._entries) > self._max_entries or self._total_bytes > self._max_bytes
            ):
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= evicted.estimated_bytes

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0


def _build_record_index(
    raw_bytes: bytes,
    line_hashes: list[tuple[int, str]],
) -> _ExcelRecordIndex:
    decoded_with_ends = raw_bytes.decode("utf-8").splitlines(keepends=True)
    line_offsets: list[int] = [0]
    pos = 0
    for line_with_end in decoded_with_ends:
        pos += len(line_with_end.encode("utf-8"))
        line_offsets.append(pos)
    all_lines = [line_with_end.rstrip("\r\n") for line_with_end in decoded_with_ends]
    total_lines = len(all_lines)
    is_dod = exl.is_canonical_dict_of_dicts(all_lines)
    spans = exl.find_top_level_record_spans(all_lines, is_dict_of_dicts=is_dod)
    total_records = len(spans)
    span_starts = [span[0] for span in spans]
    byte_spans = [(line_offsets[start_ln - 1], line_offsets[end_ln]) for start_ln, end_ln in spans]
    hash_roots = exl.extract_hash_root_fields(all_lines, line_hashes)
    id_field, record_ids, field_counts = exl.resolve_record_ids(
        msgspec.json.decode(raw_bytes), hash_roots=hash_roots
    )
    if len(record_ids) < total_records:
        record_ids.extend([None] * (total_records - len(record_ids)))
    if len(field_counts) < total_records:
        field_counts.extend([0] * (total_records - len(field_counts)))
    record_id_to_idx: dict[str, int] = {}
    for idx, rid in enumerate(record_ids[:total_records]):
        if rid is not None and rid not in record_id_to_idx:
            record_id_to_idx[rid] = idx
    localized_acc: set[int] = set()
    if spans and line_hashes:
        for line_no, _ in line_hashes:
            rec_idx = bisect_right(span_starts, line_no) - 1
            if 0 <= rec_idx < total_records and spans[rec_idx][0] <= line_no <= spans[rec_idx][1]:
                localized_acc.add(rec_idx)
    localized_indices = sorted(localized_acc)
    estimated_bytes = (
        len(raw_bytes)
        + total_records * _ESTIMATED_BYTES_PER_RECORD
        + len(line_hashes) * _ESTIMATED_BYTES_PER_LINE_HASH
    )
    return _ExcelRecordIndex(
        raw_bytes=raw_bytes,
        estimated_bytes=estimated_bytes,
        line_hashes=line_hashes,
        total_lines=total_lines,
        total_records=total_records,
        spans=spans,
        span_starts=span_starts,
        byte_spans=byte_spans,
        id_field=id_field,
        record_ids=record_ids,
        record_id_to_idx=record_id_to_idx,
        field_counts=field_counts,
        localized_indices=localized_indices,
    )


def _as_bytes(value: object) -> bytes:
    return bytes(value) if isinstance(value, (bytes, bytearray)) else b""


def _to_secondary_field(field: exl.ExcelDiffField) -> exl.ExcelDiffFieldSecondary:
    if isinstance(field, exl.ModifiedExcelField):
        return exl.ModifiedExcelFieldSecondary(diff=field.diff)
    if isinstance(field, exl.AddedExcelField):
        return exl.AddedExcelFieldSecondary(text=field.text)
    if isinstance(field, exl.RemovedExcelField):
        return exl.RemovedExcelFieldSecondary(text=field.text)
    return exl.UnchangedExcelFieldSecondary(text=field.text)


def _hydrate_diff_secondary(
    conn: sqlite3.Connection,
    *,
    channel: Channel,
    sec_locale: Locale,
    primary_id_field: str | None,
    sec_blob: exl.ExcelDiffBlob | None,
    records: list[exl.ExcelDiffRecord],
) -> list[exl.ExcelDiffRecord]:
    if not records:
        return records
    aligned_ids = sec_blob is not None and sec_blob.id_field == primary_id_field
    sec_record_ids: set[str] = set()
    by_rec_slot: dict[tuple[str, str], exl.ExcelDiffFieldSecondary] = {}
    by_mod_keys: dict[tuple[str, str], exl.ExcelDiffFieldSecondary] = {}
    by_added_key: dict[str, exl.ExcelDiffFieldSecondary] = {}
    by_removed_key: dict[str, exl.ExcelDiffFieldSecondary] = {}
    by_unchanged_key: dict[str, exl.ExcelDiffFieldSecondary] = {}
    if sec_blob is not None:
        for sec_rec in sec_blob.records:
            if aligned_ids and sec_rec.record_id is not None:
                sec_record_ids.add(sec_rec.record_id)
            for sec_fld in sec_rec.fields:
                sec_val = _to_secondary_field(sec_fld)
                if aligned_ids and sec_rec.record_id is not None:
                    by_rec_slot.setdefault((sec_rec.record_id, sec_fld.field), sec_val)
                if isinstance(sec_fld, exl.ModifiedExcelField):
                    by_mod_keys.setdefault((sec_fld.old_text_key, sec_fld.new_text_key), sec_val)
                elif isinstance(sec_fld, exl.AddedExcelField):
                    by_added_key.setdefault(sec_fld.text_key, sec_val)
                elif isinstance(sec_fld, exl.RemovedExcelField):
                    by_removed_key.setdefault(sec_fld.text_key, sec_val)
                else:
                    by_unchanged_key.setdefault(sec_fld.text_key, sec_val)

    def _match_unaligned(fld: exl.ExcelDiffField) -> exl.ExcelDiffFieldSecondary | None:
        if isinstance(fld, exl.ModifiedExcelField):
            if (hit := by_mod_keys.get((fld.old_text_key, fld.new_text_key))) is not None:
                return hit
            if fld.old_text_key == fld.new_text_key:
                return (
                    by_unchanged_key.get(fld.new_text_key)
                    or by_added_key.get(fld.new_text_key)
                    or by_removed_key.get(fld.new_text_key)
                )
            return None
        if isinstance(fld, exl.RemovedExcelField):
            return by_removed_key.get(fld.text_key)
        if isinstance(fld, exl.AddedExcelField):
            return by_added_key.get(fld.text_key) or by_unchanged_key.get(fld.text_key)
        return (
            by_unchanged_key.get(fld.text_key)
            or by_added_key.get(fld.text_key)
            or by_mod_keys.get((fld.text_key, fld.text_key))
        )

    planned: list[list[tuple[exl.ExcelDiffFieldSecondary | None, str | None]]] = []
    fallback_keys: list[str] = []
    for rec in records:
        use_aligned = aligned_ids and rec.record_id is not None
        in_sec_blob = use_aligned and rec.record_id in sec_record_ids
        row_plan: list[tuple[exl.ExcelDiffFieldSecondary | None, str | None]] = []
        for fld in rec.fields:
            if use_aligned:
                assert rec.record_id is not None
                if (hit := by_rec_slot.get((rec.record_id, fld.field))) is not None:
                    row_plan.append((hit, None))
                    continue
                if in_sec_blob:
                    row_plan.append((None, None))
                    continue
            elif (hit := _match_unaligned(fld)) is not None:
                row_plan.append((hit, None))
                continue
            if rec.change_kind == "removed":
                row_plan.append((None, None))
            else:
                lookup_key = (
                    fld.new_text_key if isinstance(fld, exl.ModifiedExcelField) else fld.text_key
                )
                fallback_keys.append(lookup_key)
                row_plan.append((None, lookup_key))
        planned.append(row_plan)

    fallback_map: dict[str, str] = {}
    if fallback_keys:
        channel_suffix = "beta" if channel == "BETA" else "rel"
        fallback_sql = (
            "SELECT r.text_key, d.text FROM text_records r "
            "JOIN distinct_texts d ON d.doc_id = r.doc_id "
            f"WHERE r.text_source = {TEXT_SOURCE_TEXTMAP} AND r.text_key IN ({{ph}}) "
            f"AND r.locale = ? AND r.in_latest_{channel_suffix} = 1"
        )
        for text_key, text in _sql.iter_chunked(
            conn,
            fallback_sql,
            fallback_keys,
            suffix=(LOCALE_TO_CODE[sec_locale],),
        ):
            fallback_map[str(text_key)] = str(text)

    hydrated: list[exl.ExcelDiffRecord] = []
    for rec, row_plan in zip(records, planned, strict=True):
        new_fields: list[exl.ExcelDiffField] = []
        for fld, (matched, fallback_key) in zip(rec.fields, row_plan, strict=True):
            sec = matched
            if (
                sec is None
                and fallback_key is not None
                and (sec_text := fallback_map.get(fallback_key)) is not None
            ):
                sec = exl.UnchangedExcelFieldSecondary(text=sec_text)
            new_fields.append(
                msgspec.structs.replace(fld, secondary=sec) if sec is not None else fld
            )
        hydrated.append(msgspec.structs.replace(rec, fields=new_fields))
    return hydrated


def _normalize_record_id(record_id: str | None) -> str | None:
    if record_id is None:
        return None
    cleaned = record_id.strip()
    if not cleaned:
        return None
    if cleaned.startswith("#"):
        cleaned = cleaned[1:].strip()
    return cleaned or None


def _compute_window(
    total: int, start_line: int | None, around_line: int | None, limit: int | None
) -> tuple[int, int, bool, int | None]:
    if total == 0:
        return 1, 0, False, None
    if limit == 0:
        anchor = start_line if start_line is not None else around_line
        start = 1 if anchor is None else min(anchor, total)
        return start, start - 1, True, None
    clamped_around = min(around_line, total) if around_line is not None else None
    if start_line is not None:
        start = min(start_line, total)
        end = total if limit is None else min(total, start + limit - 1)
        highlight = (
            clamped_around
            if clamped_around is not None and start <= clamped_around <= end
            else None
        )
    elif limit is None:
        start, end, highlight = 1, total, clamped_around
    elif clamped_around is not None:
        start = max(1, clamped_around - limit // 2)
        end = min(total, start + limit - 1)
        start, highlight = max(1, end - limit + 1), clamped_around
    else:
        start, end, highlight = 1, min(total, limit), None
    return start, end, start > 1 or end < total, highlight


def _lookup_textmap_batch(
    conn: sqlite3.Connection,
    keys: Sequence[str],
    *,
    channel: Channel,
    locale: Locale,
    sec_locale: Locale | None,
) -> tuple[dict[str, tuple[int, str]], dict[str, tuple[int, str]]]:
    if not keys:
        return {}, {}
    channel_suffix = "beta" if channel == "BETA" else "rel"
    locale_code = LOCALE_TO_CODE[locale]
    locale_clause = "AND r.locale IN (?, ?) " if sec_locale is not None else "AND r.locale = ? "
    text_sql = (
        "SELECT r.locale, r.text_key, d.doc_id, d.text FROM text_records r "
        "JOIN distinct_texts d ON d.doc_id = r.doc_id "
        f"WHERE r.text_source = {TEXT_SOURCE_TEXTMAP} AND r.text_key IN ({{ph}}) "
        f"{locale_clause}AND r.in_latest_{channel_suffix} = 1"
    )
    suffix: tuple[object, ...] = (
        (locale_code, LOCALE_TO_CODE[sec_locale]) if sec_locale is not None else (locale_code,)
    )
    primary_by_key: dict[str, tuple[int, str]] = {}
    secondary_by_key: dict[str, tuple[int, str]] = {}
    for row_locale, key, doc_id, text in _sql.iter_chunked(
        conn, text_sql, list(keys), suffix=suffix
    ):
        entry = (_validation.as_int(doc_id), str(text))
        if _validation.as_int(row_locale) == locale_code:
            primary_by_key[str(key)] = entry
        else:
            secondary_by_key[str(key)] = entry
    return primary_by_key, secondary_by_key


def _diff_blocks_contain(blocks: Sequence[object], needle: str) -> bool:
    for block in blocks:
        if isinstance(block, (DiffEqualBlock, DiffInsertBlock, DiffDeleteBlock)):
            if needle in block.text.casefold():
                return True
        elif isinstance(block, DiffReplaceBlock):
            joined = "".join(seg.text for seg in block.segments)
            if needle in joined.casefold():
                return True
    return False


def _diff_record_matches_field(rec: exl.ExcelDiffRecord, field_name: str) -> bool:
    return any(
        not isinstance(fld, exl.UnchangedExcelField)
        and (fld.field == field_name or _INDEX_SEGMENT_RE.sub("", fld.field) == field_name)
        for fld in rec.fields
    )


def _diff_record_matches_query(rec: exl.ExcelDiffRecord, needle: str) -> bool:
    cleaned_id = needle.removeprefix("#")
    if rec.record_id is not None and cleaned_id in rec.record_id.casefold():
        return True
    for fld in rec.fields:
        if needle in fld.field.casefold():
            return True
        if isinstance(fld, exl.ModifiedExcelField):
            if (
                needle in fld.old_text_key.casefold()
                or needle in fld.new_text_key.casefold()
                or _diff_blocks_contain(fld.diff, needle)
            ):
                return True
        elif needle in fld.text_key.casefold() or needle in fld.text.casefold():
            return True
        if (sec := fld.secondary) is not None:
            if isinstance(sec, exl.ModifiedExcelFieldSecondary):
                if _diff_blocks_contain(sec.diff, needle):
                    return True
            elif needle in sec.text.casefold():
                return True
    return False


def _extract_record_id_from_obj(obj: object, id_field: str | None) -> str | None:
    if id_field is None or not isinstance(obj, dict):
        return None
    if ", " in id_field:
        parts: list[str] = []
        for col in id_field.split(", "):
            val = obj.get(col)
            if type(val) is int:
                parts.append(str(val))
            elif isinstance(val, str) and val:
                parts.append(val)
            else:
                return None
        return ", ".join(parts)
    val = obj.get(id_field)
    if type(val) is int:
        return str(val)
    if isinstance(val, str) and val:
        return val
    return None


def _sample_id_field_from_bytes(
    raw: bytes,
    line_hashes: Sequence[tuple[int, str]],
    *,
    is_dict_of_dicts: bool,
) -> str | None:
    if is_dict_of_dicts or not raw.startswith(b"["):
        return None
    if len(raw) <= 1_048_576:
        sample_lines = raw.decode("utf-8").splitlines()
        roots = exl.extract_hash_root_fields(sample_lines, line_hashes)
        return exl.resolve_record_ids(msgspec.json.decode(raw), hash_roots=roots)[0]
    pos = 0
    seen = 0
    cut = -1
    while seen < 256:
        found = raw.find(b"\n  },", pos)
        if found == -1:
            break
        cut = found + 4
        pos = cut + 1
        seen += 1
    if cut <= 0:
        sample_lines = raw.decode("utf-8").splitlines()
        roots = exl.extract_hash_root_fields(sample_lines, line_hashes)
        return exl.resolve_record_ids(msgspec.json.decode(raw), hash_roots=roots)[0]
    sample_bytes = raw[:cut] + b"\n]"
    try:
        sample_payload = msgspec.json.decode(sample_bytes)
    except msgspec.DecodeError:
        return None
    sample_lines = sample_bytes.decode("utf-8").splitlines()
    roots = exl.extract_hash_root_fields(sample_lines, line_hashes)
    return exl.resolve_record_ids(sample_payload, hash_roots=roots)[0]


def _extract_dict_of_dicts_key(first_line: str) -> str | None:
    stripped = first_line.strip()
    if not stripped.startswith('"'):
        return None
    sep = stripped.find('": ', 1)
    if sep == -1:
        return None
    return stripped[1:sep]


def _is_raw_dict_of_dicts(raw: bytes) -> bool:
    if not raw.startswith(b"{\n"):
        return False
    first_nl = raw.find(b"\n", 2)
    if first_nl == -1:
        return False
    second_line = raw[2:first_nl]
    return second_line.startswith(b'  "') and second_line.endswith((b": {", b": {}", b": {},"))


class ExcelService:
    def __init__(
        self,
        *,
        db_conn: SqliteConnectionPool,
        autocomplete: AutocompleteService,
        manifest: Manifest,
        has_beta: bool,
        version_labels: Mapping[int, str] | None = None,
        text_service: TextService | None = None,
        limits: m.QueryLimits = _validation.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._autocomplete = db_conn, autocomplete
        self._manifest, self._has_beta, self._limits = manifest, has_beta, limits
        self._version_labels: Mapping[int, str] = (
            version_labels if version_labels is not None else {}
        )
        self._text_service = text_service
        self._record_index_cache = _ExcelRecordIndexCache()

    def clear_cache(self) -> None:
        self._record_index_cache.clear()

    def _version_label_opt(self, raw: object) -> str | None:
        if raw is None:
            return None
        code = _validation.as_int(raw)
        if code <= 0:
            return None
        return self._version_labels.get(code) or format_version(code)

    def _validate(self, channel: Channel, locale: Locale) -> tuple[str | None, str | None]:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        _validation.validate_locale(locale)
        if channel == "BETA":
            if self._manifest.latest_rel is not None and self._manifest.latest_beta is not None:
                return self._manifest.latest_rel, self._manifest.latest_beta
            return None, None
        return self._manifest.previous_rel, self._manifest.latest_rel

    def list_files(
        self, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ExcelFileListResponse:
        self._validate(channel, locale)
        channel_suffix = "beta" if channel == "BETA" else "rel"
        sql = (
            f"SELECT ef.filename, ef.in_rel, ef.in_beta, ef.first_seen_code, "
            f"ef.line_count_{channel_suffix} AS line_count, "
            f"ef.hash_count_{channel_suffix} AS hash_count, "
            f"ef.record_count_{channel_suffix} AS record_count, "
            f"ef.byte_size_{channel_suffix} AS byte_size, "
            "ec.change_kind, ec.added_records, ec.removed_records, ec.modified_records "
            "FROM excel_files ef "
            "LEFT JOIN excel_changelogs ec ON ec.filename = ef.filename "
            f"AND ec.channel = ? AND ec.locale = ? WHERE ef.in_{channel_suffix} = 1 "
            "ORDER BY ef.filename ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, (channel, LOCALE_TO_CODE[locale]))
        for row in rows:
            row["first_seen"] = self._version_label_opt(row["first_seen_code"])
            if row["change_kind"] is not None:
                row["diff"] = msgspec.convert(row, m.ExcelDiffCounts, strict=False)
        return m.ExcelFileListResponse(
            channel=channel,
            locale=locale,
            files=_sql.convert_rows(m.ExcelFileSummary, rows),
        )

    def get_file(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        around_line: int | None = None,
        start_line: int | None = None,
        limit: int | msgspec.UnsetType | None = msgspec.UNSET,
        secondary_locale: Locale | None = None,
        align_records: bool = False,
        record_id: str | None = None,
    ) -> m.ExcelFileResponse:
        self._validate(channel, locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        for param_name, param_val in (("around_line", around_line), ("start_line", start_line)):
            if param_val is not None and param_val < 1:
                raise ValueError(f"{param_name} must be >= 1")
        cleaned_record_id = _normalize_record_id(record_id)
        default_window = (
            500 if self._limits.max_excel_limit is None else min(500, self._limits.max_excel_limit)
        )
        auto_full = limit is msgspec.UNSET and start_line is None
        explicit_limit: int | None = (
            None if auto_full else (default_window if limit is msgspec.UNSET else limit)
        )
        if not auto_full:
            _validation.validate_limit(explicit_limit, self._limits.max_excel_limit, name="limit")

        norm_name = normalize_excel_name(filename)
        channel_suffix = "beta" if channel == "BETA" else "rel"
        meta_only = not auto_full and explicit_limit == 0
        columns = (
            f"ef.first_seen_code, ef.line_count_{channel_suffix} AS line_count, "
            f"ef.hash_count_{channel_suffix} AS hash_count, "
            f"ef.record_count_{channel_suffix} AS record_count, "
            f"ef.byte_size_{channel_suffix} AS byte_size"
            if meta_only
            else (
                "ef.first_seen_code, efc.content_zstd, efc.line_hashes_zstd, "
                f"ef.hash_count_{channel_suffix} AS hash_count, "
                f"ef.record_count_{channel_suffix} AS record_count, "
                f"ef.byte_size_{channel_suffix} AS byte_size"
            )
        )
        sql = (
            f"SELECT {columns}, ec.change_kind, ec.added_records, ec.removed_records, "
            "ec.modified_records FROM excel_files ef "
            "JOIN excel_file_contents efc ON efc.file_id = ef.file_id "
            "LEFT JOIN excel_changelogs ec ON ec.filename = ef.filename "
            "AND ec.channel = ? AND ec.locale = ? WHERE ef.filename = ? AND efc.channel = ?"
        )
        locale_code = LOCALE_TO_CODE[locale]
        with self._db_conn.acquire() as conn:
            if not (
                rows := _sql.query_dicts(conn, sql, (channel, locale_code, norm_name, channel))
            ):
                raise KeyError(f"Excel file not found: {norm_name!r} (channel={channel})")
            row = rows[0]
            hash_count = _validation.as_int(row["hash_count"])
            record_count = _validation.as_int(row["record_count"])
            byte_size = _validation.as_int(row["byte_size"])
            first_seen = self._version_label_opt(row["first_seen_code"])
            id_field: str | None = None
            window_lines: list[str] = []
            annotations: list[m.ExcelLineAnnotation] = []
            if meta_only:
                total = _validation.as_int(row["line_count"])
                start_ln, end_ln, is_windowed, highlight_ln = _compute_window(
                    total, start_line, around_line, 0
                )
            else:
                raw_bytes = exl.decompress_excel_bytes(_as_bytes(row["content_zstd"]))
                if byte_size == 0:
                    byte_size = len(raw_bytes)
                all_lines = raw_bytes.decode("utf-8").splitlines()
                line_hashes = exl.decode_line_hashes(_as_bytes(row["line_hashes_zstd"]))
                total = len(all_lines)
                is_dod = exl.is_canonical_dict_of_dicts(all_lines)
                spans: list[tuple[int, int]] | None = None
                effective_around = around_line
                if cleaned_record_id is not None:
                    spans = exl.find_top_level_record_spans(all_lines, is_dict_of_dicts=is_dod)
                    hash_roots = exl.extract_hash_root_fields(all_lines, line_hashes)
                    id_field, rec_ids, _ = exl.resolve_record_ids(
                        msgspec.json.decode(raw_bytes), hash_roots=hash_roots
                    )
                    target_idx = next(
                        (
                            idx
                            for idx, rid in enumerate(rec_ids)
                            if rid is not None and rid == cleaned_record_id
                        ),
                        None,
                    )
                    if target_idx is None or target_idx >= len(spans):
                        raise KeyError(
                            f"Record {cleaned_record_id!r} not found in {norm_name!r} "
                            f"(channel={channel})"
                        )
                    effective_around = spans[target_idx][0]
                window_limit: int | None = None if auto_full else explicit_limit
                if auto_full and total > self._limits.excel_full_threshold:
                    window_limit = (
                        self._limits.max_excel_limit
                        if align_records and self._limits.max_excel_limit is not None
                        else default_window
                    )
                start_ln, end_ln, is_windowed, highlight_ln = _compute_window(
                    total, start_line, effective_around, window_limit
                )
                if align_records and is_windowed and start_ln <= end_ln:
                    if spans is None:
                        spans = exl.find_top_level_record_spans(all_lines, is_dict_of_dicts=is_dod)
                    start_ln, end_ln = exl.align_line_window_to_records(
                        spans, start_ln, end_ln, total_lines=total
                    )
                    is_windowed = start_ln > 1 or end_ln < total
                    if effective_around is not None:
                        clamped_eff = min(effective_around, total)
                        if start_ln <= clamped_eff <= end_ln:
                            highlight_ln = clamped_eff
                if record_count == 0:
                    if spans is None:
                        spans = exl.find_top_level_record_spans(all_lines, is_dict_of_dicts=is_dod)
                    record_count = len(spans)
                window_lines = all_lines[start_ln - 1 : end_ln] if start_ln <= end_ln else []
                window_line_hashes = (
                    line_hashes[
                        bisect_left(line_hashes, (start_ln, "")) : bisect_left(
                            line_hashes, (end_ln + 1, "")
                        )
                    ]
                    if window_lines and line_hashes
                    else []
                )
                if window_line_hashes:
                    primary_by_key, secondary_by_key = _lookup_textmap_batch(
                        conn,
                        [text_key for _, text_key in window_line_hashes],
                        channel=channel,
                        locale=locale,
                        sec_locale=sec_locale,
                    )
                    annotations = [
                        m.ExcelLineAnnotation(
                            line=line_no,
                            text_key=text_key,
                            doc_id=(
                                primary[0]
                                if (primary := primary_by_key.get(text_key)) is not None
                                else None
                            ),
                            text=primary[1] if primary is not None else None,
                            secondary_doc_id=(
                                sec[0]
                                if (sec := secondary_by_key.get(text_key)) is not None
                                else None
                            ),
                            secondary_text=sec[1] if sec is not None else None,
                        )
                        for line_no, text_key in window_line_hashes
                    ]
        diff = (
            msgspec.convert(row, m.ExcelDiffCounts, strict=False)
            if row["change_kind"] is not None
            else None
        )
        return m.ExcelFileResponse(
            filename=norm_name,
            channel=channel,
            locale=locale,
            secondary_locale=sec_locale,
            first_seen=first_seen,
            total_lines=total,
            start_line=start_ln,
            end_line=end_ln,
            is_windowed=is_windowed,
            highlight_line=highlight_ln,
            hash_count=hash_count,
            record_count=record_count,
            byte_size=byte_size,
            id_field=id_field,
            content="\n".join(window_lines),
            annotations=annotations,
            diff=diff,
        )

    def get_records(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        query: str | None = None,
        scope: ExcelSearchScope = "text",
        around_line: int | None = None,
        record_id: str | None = None,
        page: int = 1,
        limit: int = 25,
        max_raw_matches: int = _DEFAULT_MAX_RAW_MATCHES,
    ) -> m.ExcelRecordsResponse:
        self._validate(channel, locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        if scope not in ("text", "raw"):
            raise ValueError(f"Invalid Excel search scope: {scope!r}")
        if page < 1:
            raise ValueError("page must be >= 1")
        if limit < 1 or limit > _MAX_RECORDS_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_RECORDS_PAGE_LIMIT}")
        if around_line is not None and around_line < 1:
            raise ValueError("around_line must be >= 1")
        cleaned_q = query.strip() if query is not None and query.strip() else None
        if cleaned_q is not None:
            if len(cleaned_q) > MAX_SEARCH_QUERY_CHARS:
                raise ValueError(f"query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
            if scope == "raw" and len(cleaned_q) < _MIN_RAW_SEARCH_CHARS:
                raise ValueError(
                    f"Raw JSON search requires at least {_MIN_RAW_SEARCH_CHARS} characters"
                )
        cleaned_record_id = _normalize_record_id(record_id)

        norm_name = normalize_excel_name(filename)
        channel_suffix = "beta" if channel == "BETA" else "rel"
        locale_code = LOCALE_TO_CODE[locale]
        cache_key = (channel, norm_name)
        cached_index = self._record_index_cache.get(cache_key)
        select_blobs = (
            "" if cached_index is not None else "efc.content_zstd, efc.line_hashes_zstd, "
        )
        sql = (
            f"SELECT ef.first_seen_code, ef.line_count_{channel_suffix} AS line_count, "
            f"ef.hash_count_{channel_suffix} AS hash_count, "
            f"ef.record_count_{channel_suffix} AS record_count, "
            f"ef.byte_size_{channel_suffix} AS byte_size, "
            f"{select_blobs}"
            "ec.change_kind, ec.added_records, ec.removed_records, ec.modified_records, "
            "ec.diff_zstd FROM excel_files ef "
            "JOIN excel_file_contents efc ON efc.file_id = ef.file_id "
            "LEFT JOIN excel_changelogs ec ON ec.filename = ef.filename "
            "AND ec.channel = ? AND ec.locale = ? WHERE ef.filename = ? AND efc.channel = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (
                rows := _sql.query_dicts(conn, sql, (channel, locale_code, norm_name, channel))
            ):
                raise KeyError(f"Excel file not found: {norm_name!r} (channel={channel})")
            row = rows[0]

        text_search_scores: dict[str, float] = {}
        text_search_capped = False
        if cleaned_q is not None and scope == "text" and self._text_service is not None:
            text_search_scores, text_search_capped = self._text_service.find_excel_matching_keys(
                norm_name,
                cleaned_q,
                channel=channel,
                locale=locale,
                secondary_locale=sec_locale,
                max_docs=max_raw_matches,
            )

        if cached_index is not None:
            raw_bytes = cached_index.raw_bytes
            line_hashes = cached_index.line_hashes
        else:
            raw_bytes = exl.decompress_excel_bytes(_as_bytes(row["content_zstd"]))
            line_hashes = exl.decode_line_hashes(_as_bytes(row["line_hashes_zstd"]))
        first_seen = self._version_label_opt(row["first_seen_code"])
        hash_count = _validation.as_int(row["hash_count"])
        total_lines = _validation.as_int(row["line_count"])
        total_records = _validation.as_int(row["record_count"])
        byte_size = _validation.as_int(row["byte_size"]) or len(raw_bytes)
        diff = (
            msgspec.convert(row, m.ExcelDiffCounts, strict=False)
            if row["change_kind"] is not None
            else None
        )
        raw_diff_blob = _as_bytes(row["diff_zstd"])
        diff_blob = exl.decode_excel_diff_blob(raw_diff_blob) if raw_diff_blob else None
        change_by_line: dict[int, ChangeKind] = {}
        if diff_blob is not None:
            for diff_rec in diff_blob.records:
                if diff_rec.new_line is not None and diff_rec.change_kind != "removed":
                    change_by_line[diff_rec.new_line] = diff_rec.change_kind

        page_specs: list[
            tuple[
                int,
                str | None,
                int,
                int,
                list[str],
                int,
                list[m.ExcelRecordMatchedLine],
            ]
        ] = []
        id_field: str | None = diff_blob.id_field if diff_blob is not None else None
        matched_total = 0
        matched_capped = False
        resolved_page = page
        highlight_record_index: int | None = None
        highlight_line: int | None = None

        if cleaned_q is not None and scope == "raw":
            is_dod = _is_raw_dict_of_dicts(raw_bytes)
            if id_field is None and not is_dod:
                id_field = (
                    cached_index.id_field
                    if cached_index is not None
                    else _sample_id_field_from_bytes(
                        raw_bytes, line_hashes, is_dict_of_dicts=is_dod
                    )
                )
            raw_matches, matched_capped = exl.search_raw_excel_records(
                raw_bytes,
                cleaned_q,
                is_dict_of_dicts=is_dod,
                max_matches=max_raw_matches,
            )
            matched_total = len(raw_matches)
            offset = (resolved_page - 1) * limit
            selected = raw_matches[offset : offset + limit]
            is_list_json = raw_bytes.startswith(b"[")
            prev_offset = 0
            prev_line = 1
            prev_rec_end = 0
            prev_rec_count = 0
            raw_len = len(raw_bytes)
            for rec_start, rec_end, snippets in selected:
                start_ln = prev_line + raw_bytes.count(b"\n", prev_offset, rec_start)
                if is_list_json:
                    count_end = min(raw_len, rec_start + 3)
                    rec_idx = prev_rec_count + raw_bytes.count(b"\n  {", prev_rec_end, count_end)
                    if rec_idx == 0:
                        rec_idx = 1
                    prev_rec_count = rec_idx
                    prev_rec_end = count_end
                else:
                    rec_idx = offset + len(page_specs) + 1
                prev_offset = rec_start
                prev_line = start_ln
                slice_bytes = raw_bytes[rec_start:rec_end]
                rec_lines = slice_bytes.decode("utf-8").splitlines()
                end_ln = start_ln + max(0, len(rec_lines) - 1)
                raw_for_decode = slice_bytes.rstrip(b",")
                rid: str | None = None
                total_fields = 0
                if is_dod and rec_lines:
                    rid = _extract_dict_of_dicts_key(rec_lines[0])
                    brace_pos = raw_for_decode.find(b"{")
                    if brace_pos != -1:
                        try:
                            parsed_obj = msgspec.json.decode(raw_for_decode[brace_pos:])
                            if isinstance(parsed_obj, dict):
                                total_fields = len(parsed_obj)
                        except msgspec.DecodeError:
                            pass
                else:
                    try:
                        parsed_obj = msgspec.json.decode(raw_for_decode)
                        if isinstance(parsed_obj, dict):
                            total_fields = len(parsed_obj)
                            rid = _extract_record_id_from_obj(parsed_obj, id_field)
                    except msgspec.DecodeError:
                        pass
                matched_lines = [
                    m.ExcelRecordMatchedLine(
                        line=start_ln + raw_bytes.count(b"\n", rec_start, snip_off),
                        content=snip_text.strip(),
                    )
                    for snip_off, snip_text in snippets
                ]
                page_specs.append(
                    (rec_idx, rid, start_ln, end_ln, rec_lines, total_fields, matched_lines)
                )
            if total_lines == 0:
                total_lines = raw_bytes.count(b"\n") + 1
            if total_records == 0:
                total_records = (
                    raw_bytes.count(b"\n  {")
                    if is_list_json
                    else len(
                        exl.find_top_level_record_spans(
                            raw_bytes.decode("utf-8").splitlines(), is_dict_of_dicts=is_dod
                        )
                    )
                )
        else:
            if cached_index is None:
                rec_index = _build_record_index(raw_bytes, line_hashes)
                self._record_index_cache.put(cache_key, rec_index)
            else:
                rec_index = cached_index
            total_lines = rec_index.total_lines
            spans = rec_index.spans
            span_starts = rec_index.span_starts
            byte_spans = rec_index.byte_spans
            total_records = rec_index.total_records
            id_field = rec_index.id_field or id_field
            record_ids = rec_index.record_ids
            field_counts = rec_index.field_counts

            if cleaned_q is not None:
                exact_indices: list[int] = []
                exact_seen: set[int] = set()
                cleaned_id = cleaned_q.removeprefix("#")
                for idx, rid in enumerate(record_ids[:total_records]):
                    if rid is not None and rid == cleaned_id:
                        exact_indices.append(idx)
                        exact_seen.add(idx)
                matched_capped = text_search_capped
                scored_records: dict[int, float] = {}
                is_digit_key = is_ascii_int(cleaned_id, allow_negative=True)
                if spans and line_hashes and (text_search_scores or is_digit_key):
                    for line_no, text_key in line_hashes:
                        score = text_search_scores.get(text_key)
                        exact_key_hit = is_digit_key and text_key == cleaned_id
                        if score is None and not exact_key_hit:
                            continue
                        rec_idx = bisect_right(span_starts, line_no) - 1
                        if not (
                            0 <= rec_idx < total_records
                            and spans[rec_idx][0] <= line_no <= spans[rec_idx][1]
                        ):
                            continue
                        if exact_key_hit and rec_idx not in exact_seen:
                            exact_seen.add(rec_idx)
                            exact_indices.append(rec_idx)
                            continue
                        if score is not None and rec_idx not in exact_seen:
                            prev_score = scored_records.get(rec_idx)
                            if prev_score is None or score > prev_score:
                                scored_records[rec_idx] = score
                ranked_text_indices = [
                    rec_idx
                    for rec_idx, _ in sorted(
                        scored_records.items(),
                        key=lambda item: (-item[1], item[0]),
                    )
                ]
                matched_indices = exact_indices + ranked_text_indices
                matched_total = len(matched_indices)
                offset = (resolved_page - 1) * limit
                chosen = matched_indices[offset : offset + limit]
            else:
                localized_indices = rec_index.localized_indices
                target_idx: int | None = None
                if cleaned_record_id is not None:
                    target_idx = rec_index.record_id_to_idx.get(cleaned_record_id)
                    if target_idx is None:
                        raise KeyError(
                            f"Record {cleaned_record_id!r} not found in {norm_name!r} "
                            f"(channel={channel})"
                        )
                    highlight_record_index = target_idx + 1
                    highlight_line = spans[target_idx][0]
                elif around_line is not None and spans:
                    clamped_ln = min(around_line, total_lines)
                    cand = bisect_right(span_starts, clamped_ln) - 1
                    cand = max(0, min(cand, total_records - 1))
                    target_idx = cand
                    highlight_record_index = cand + 1
                    highlight_line = clamped_ln
                if target_idx is not None:
                    pos = bisect_left(localized_indices, target_idx)
                    if pos < len(localized_indices) and localized_indices[pos] == target_idx:
                        matched_total = len(localized_indices)
                        resolved_page = pos // limit + 1
                        offset = (resolved_page - 1) * limit
                        chosen = localized_indices[offset : offset + limit]
                    else:
                        matched_total = 1
                        resolved_page = 1
                        chosen = [target_idx]
                else:
                    matched_total = len(localized_indices)
                    offset = (resolved_page - 1) * limit
                    chosen = localized_indices[offset : offset + limit]

            for rec_idx in chosen:
                start_ln, end_ln = spans[rec_idx]
                b_start, b_end = byte_spans[rec_idx]
                rec_lines = raw_bytes[b_start:b_end].decode("utf-8").splitlines()
                page_specs.append(
                    (
                        rec_idx + 1,
                        record_ids[rec_idx],
                        start_ln,
                        end_ln,
                        rec_lines,
                        field_counts[rec_idx],
                        [],
                    )
                )

        per_record_hashes: list[list[tuple[int, str]]] = []
        all_page_keys: list[str] = []
        for _, _, start_ln, end_ln, _, _, _ in page_specs:
            rec_lh = (
                line_hashes[
                    bisect_left(line_hashes, (start_ln, "")) : bisect_left(
                        line_hashes, (end_ln + 1, "")
                    )
                ]
                if line_hashes
                else []
            )
            per_record_hashes.append(rec_lh)
            all_page_keys.extend(text_key for _, text_key in rec_lh)

        if all_page_keys:
            with self._db_conn.acquire() as conn:
                primary_by_key, secondary_by_key = _lookup_textmap_batch(
                    conn,
                    list(dict.fromkeys(all_page_keys)),
                    channel=channel,
                    locale=locale,
                    sec_locale=sec_locale,
                )
        else:
            primary_by_key, secondary_by_key = {}, {}

        records_out: list[m.ExcelRecordView] = []
        for (
            rec_idx,
            rid,
            start_ln,
            end_ln,
            rec_lines,
            total_fields,
            matched_lines,
        ), rec_lh in zip(page_specs, per_record_hashes, strict=True):
            target_lines = {line_no for line_no, _ in rec_lh}
            line_paths = exl.index_record_line_paths(
                rec_lines, start_line=start_ln, target_lines=target_lines
            )
            text_fields: list[m.ExcelRecordTextField] = []
            top_text_roots: set[str] = set()
            for line_no, text_key in rec_lh:
                field_path = line_paths.get(line_no, f"L{line_no}")
                root_field = field_path.split(".", 1)[0].split("[", 1)[0]
                if root_field:
                    top_text_roots.add(root_field)
                primary = primary_by_key.get(text_key)
                sec = secondary_by_key.get(text_key)
                text_fields.append(
                    m.ExcelRecordTextField(
                        field=field_path,
                        line=line_no,
                        text_key=text_key,
                        doc_id=primary[0] if primary is not None else None,
                        text=primary[1] if primary is not None else None,
                        secondary_doc_id=sec[0] if sec is not None else None,
                        secondary_text=sec[1] if sec is not None else None,
                    )
                )
            other_count = max(0, total_fields - len(top_text_roots))
            records_out.append(
                m.ExcelRecordView(
                    record_index=rec_idx,
                    record_id=rid,
                    start_line=start_ln,
                    end_line=end_ln,
                    other_field_count=other_count,
                    change_kind=change_by_line.get(start_ln),
                    text_fields=text_fields,
                    matched_raw_lines=matched_lines,
                    raw_json="\n".join(rec_lines),
                )
            )

        return m.ExcelRecordsResponse(
            filename=norm_name,
            channel=channel,
            locale=locale,
            secondary_locale=sec_locale,
            first_seen=first_seen,
            total_lines=total_lines,
            total_records=total_records,
            hash_count=hash_count,
            byte_size=byte_size,
            id_field=id_field,
            query=cleaned_q,
            scope=scope,
            matched_total=matched_total,
            matched_capped=matched_capped,
            page=resolved_page,
            limit=limit,
            highlight_record_index=highlight_record_index,
            highlight_line=highlight_line,
            diff=diff,
            records=records_out,
        )

    def changelog(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_kind: ChangeKind | None = None,
    ) -> m.ExcelChangelogResponse:
        from_ver, to_ver = self._validate(channel, locale)
        if change_kind is not None:
            _validation.validate_change_kind(change_kind)
        locale_code = LOCALE_TO_CODE[locale]
        kind_filter_sql = " AND change_kind = ?" if change_kind is not None else ""
        params = [channel, locale_code, *(() if change_kind is None else (change_kind,))]
        summary_sql = (
            "SELECT COALESCE(SUM(change_kind = 'added'), 0) AS added_files, "
            "COALESCE(SUM(change_kind = 'modified'), 0) AS modified_files, "
            "COALESCE(SUM(added_records), 0) AS added_records, "
            "COALESCE(SUM(modified_records), 0) AS modified_records, "
            "COALESCE(SUM(removed_records), 0) AS removed_records "
            "FROM excel_changelogs WHERE channel = ? AND locale = ?"
        )
        entries_sql = (
            "SELECT filename, change_kind, added_records, removed_records, modified_records "
            f"FROM excel_changelogs WHERE channel = ? AND locale = ?{kind_filter_sql} "
            "ORDER BY CASE change_kind WHEN 'modified' THEN 0 ELSE 1 END, filename ASC"
        )
        with self._db_conn.acquire() as conn:
            summary = _sql.query_structs(
                conn, m.ExcelChangelogSummary, summary_sql, (channel, locale_code)
            )
            entries = _sql.query_structs(conn, m.ExcelChangelogEntry, entries_sql, params)
        return m.ExcelChangelogResponse(
            channel=channel,
            locale=locale,
            from_version=from_ver,
            to_version=to_ver,
            summary=summary[0] if summary else m.ExcelChangelogSummary(),
            entries=entries,
        )

    def get_diff(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_kind: ExcelChangeKind | None = None,
        secondary_locale: Locale | None = None,
        field: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> m.ExcelDiffResponse:
        from_ver, to_ver = self._validate(channel, locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        if change_kind is not None:
            _validation.validate_excel_change_kind(change_kind)
        if limit is not None and limit < 0:
            raise ValueError("limit must be non-negative")
        if offset < 0:
            raise ValueError("offset must be non-negative")
        cleaned_field = field.strip() if field is not None and field.strip() else None
        cleaned_query = query.strip() if query is not None and query.strip() else None
        if cleaned_query is not None and len(cleaned_query) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        norm_name = normalize_excel_name(filename)
        locale_code = LOCALE_TO_CODE[locale]
        locale_clause = "ec.locale IN (?, ?)" if sec_locale is not None else "ec.locale = ?"
        sql = (
            "SELECT ec.locale, ec.change_kind, ec.added_records, ec.removed_records, "
            "ec.modified_records, ec.diff_zstd, ef.first_seen_code "
            "FROM excel_changelogs ec "
            "LEFT JOIN excel_files ef ON ef.filename = ec.filename "
            f"WHERE ec.channel = ? AND ec.filename = ? AND {locale_clause}"
        )
        params: tuple[object, ...] = (
            (channel, norm_name, locale_code, LOCALE_TO_CODE[sec_locale])
            if sec_locale is not None
            else (channel, norm_name, locale_code)
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, params)
            by_locale = {_validation.as_int(r["locale"]): r for r in rows}
            if (row := by_locale.get(locale_code)) is None:
                raise KeyError(
                    f"Excel diff not found: {norm_name!r} (channel={channel}, locale={locale})"
                )
            first_seen = self._version_label_opt(row["first_seen_code"])
            raw_blob = _as_bytes(row["diff_zstd"])
            blob = exl.decode_excel_diff_blob(raw_blob) if raw_blob else None
            records = blob.records if blob else []
            if change_kind is not None:
                records = [rec for rec in records if rec.change_kind == change_kind]
            if cleaned_field is not None:
                records = [rec for rec in records if _diff_record_matches_field(rec, cleaned_field)]

            sec_blob: exl.ExcelDiffBlob | None = None
            if sec_locale is not None and records:
                sec_row = by_locale.get(LOCALE_TO_CODE[sec_locale])
                sec_raw = _as_bytes(sec_row["diff_zstd"]) if sec_row is not None else b""
                sec_blob = exl.decode_excel_diff_blob(sec_raw) if sec_raw else None

            if cleaned_query is not None:
                if sec_locale is not None and records:
                    records = _hydrate_diff_secondary(
                        conn,
                        channel=channel,
                        sec_locale=sec_locale,
                        primary_id_field=blob.id_field if blob else None,
                        sec_blob=sec_blob,
                        records=records,
                    )
                needle = cleaned_query.casefold()
                records = [rec for rec in records if _diff_record_matches_query(rec, needle)]
                total_records = len(records)
                if limit is not None:
                    records = records[offset : offset + limit]
                elif offset > 0:
                    records = records[offset:]
            else:
                total_records = len(records)
                if limit is not None:
                    records = records[offset : offset + limit]
                elif offset > 0:
                    records = records[offset:]
                if sec_locale is not None and records:
                    records = _hydrate_diff_secondary(
                        conn,
                        channel=channel,
                        sec_locale=sec_locale,
                        primary_id_field=blob.id_field if blob else None,
                        sec_blob=sec_blob,
                        records=records,
                    )
        return m.ExcelDiffResponse(
            filename=norm_name,
            channel=channel,
            locale=locale,
            secondary_locale=sec_locale,
            from_version=from_ver,
            to_version=to_ver,
            first_seen=first_seen,
            counts=msgspec.convert(row, m.ExcelDiffCounts, strict=False),
            id_field=blob.id_field if blob else None,
            total_records=total_records,
            limit=limit,
            offset=offset,
            field_summaries=blob.field_summaries if blob else [],
            records=records,
        )

    def get_raw_content(self, filename: str, *, channel: Channel = "REL") -> tuple[str, bytes]:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        norm_name = normalize_excel_name(filename)
        sql = (
            "SELECT efc.content_zstd FROM excel_files ef "
            "JOIN excel_file_contents efc ON efc.file_id = ef.file_id "
            "WHERE ef.filename = ? AND efc.channel = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (rows := _sql.query_dicts(conn, sql, (norm_name, channel))):
                raise KeyError(f"Excel file not found: {norm_name!r} (channel={channel})")
            return norm_name, exl.decompress_excel_bytes(_as_bytes(rows[0]["content_zstd"]))

    def get_file_annotations(
        self,
        filename: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
    ) -> tuple[str, list[int], list[str], dict[str, str]]:
        self._validate(channel, locale)
        norm_name = normalize_excel_name(filename)
        sql = (
            "SELECT efc.line_hashes_zstd FROM excel_files ef "
            "JOIN excel_file_contents efc ON efc.file_id = ef.file_id "
            "WHERE ef.filename = ? AND efc.channel = ?"
        )
        with self._db_conn.acquire() as conn:
            if not (rows := _sql.query_dicts(conn, sql, (norm_name, channel))):
                raise KeyError(f"Excel file not found: {norm_name!r} (channel={channel})")
            line_hashes = exl.decode_line_hashes(_as_bytes(rows[0]["line_hashes_zstd"]))
            if not line_hashes:
                return norm_name, [], [], {}
            lines = [line_no for line_no, _ in line_hashes]
            keys = [text_key for _, text_key in line_hashes]
            channel_suffix = "beta" if channel == "BETA" else "rel"
            text_sql = (
                "SELECT r.text_key, d.text FROM text_records r "
                "JOIN distinct_texts d ON d.doc_id = r.doc_id "
                f"WHERE r.text_source = {TEXT_SOURCE_TEXTMAP} AND r.text_key IN ({{ph}}) "
                f"AND r.locale = ? AND r.in_latest_{channel_suffix} = 1"
            )
            texts = {
                str(text_key): str(text)
                for text_key, text in _sql.iter_chunked(
                    conn,
                    text_sql,
                    keys,
                    suffix=(LOCALE_TO_CODE[locale],),
                )
            }
            return norm_name, lines, keys, texts

    def autocomplete_files(
        self, query: str, *, channel: Channel = "REL", limit: int | None = 20
    ) -> list[str]:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        return self._autocomplete.autocomplete_excel_files(query, channel=channel, limit=limit)
