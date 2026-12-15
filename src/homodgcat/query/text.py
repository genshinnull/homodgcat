from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

import msgspec
import tantivy

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.models import (
    CODE_TO_LOCALE,
    CODE_TO_TEXT_SOURCE,
    LOCALE_CHS,
    LOCALE_EN,
    LOCALE_TO_CODE,
    REF_KIND_DIALOGUE,
    REF_KIND_EXCEL,
    REF_KIND_TO_CODE,
    TEXT_SOURCE_SUBTITLE,
    TEXT_SOURCE_TO_CODE,
    DistinctTextRow,
)
from homodgcat.core.diff import compute_diff_blocks, decode_diff_json
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.tokenize import (
    MAX_EXACT_DEPTH,
    MAX_EXACT_TERMS,
    MAX_SEARCH_QUERY_CHARS,
    normalize_for_search,
)
from homodgcat.core.types import (
    TEXT_SOURCE_RANK,
    TEXT_SOURCES,
    ChangeKind,
    Channel,
    Locale,
    SearchSort,
    TextSource,
    normalize_excel_name,
)
from homodgcat.core.version import encode_version
from homodgcat.query import _sql, _validation
from homodgcat.query import models as m
from homodgcat.query import tantivy_query as tq
from homodgcat.query._validation import _ResolvedTextFilter
from homodgcat.query.dialogue import fetch_dialogue_refs_for_keys, fetch_subtitle_refs_for_keys
from homodgcat.query.highlight import compute_highlights

_WS_RE = re.compile(
    r"^[ \t\n\r\x0b\x0c\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$"
)
_RECORD_COLS = (
    "r.doc_id, r.text_key, r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta"
)
_DISTINCT_COLS = (
    "d.doc_id, d.locale, d.text_source, d.text, d.ruby_json, "
    "d.value_first_seen_code, d.in_latest_rel, d.in_latest_beta, d.has_rel"
)
_JOIN_CHANGELOG_RECORD = (
    "JOIN text_records r ON r.doc_id = cl.new_doc_id AND r.text_key = cl.text_key "
    "AND r.text_source = cl.text_source AND r.locale = cl.locale"
)
_DESC_SORTS = frozenset({"relevance", "newest", "alpha_desc", "length_desc"})
_BETA_PHASES = (
    " AND r.in_latest_beta = 1 AND r.in_latest_rel = 1",
    " AND r.in_latest_beta = 1 AND r.in_latest_rel = 0",
    " AND r.in_latest_beta = 0 AND r.in_latest_rel = 1",
    " AND r.in_latest_beta = 0 AND r.in_latest_rel = 0",
)
_REL_PHASES = (" AND r.in_latest_rel = 1", " AND r.in_latest_rel = 0")
_SOURCE_RANK_SQL = (
    "CASE r.text_source "
    + " ".join(
        f"WHEN {TEXT_SOURCE_TO_CODE[src]} THEN {rank}" for src, rank in TEXT_SOURCE_RANK.items()
    )
    + f" ELSE {len(TEXT_SOURCE_RANK)} END ASC"
)

type _SortOrder = tuple[str | None, tantivy.Order | None]
type _DocCandidate = tuple[float, int, int]


class _TextRecordSqlRow(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    doc_id: int
    text_key: str
    pair_first_seen_code: int
    span_id: int
    in_latest_rel: bool
    in_latest_beta: bool


class _ModifiedCandidate(NamedTuple):
    old_doc_id: int
    new_doc_id: int
    diff_json: str
    key_count: int
    score: float
    sort_key: int


def _presence_sql(channel: Channel, include_history: bool) -> str | None:
    if not include_history:
        return f"r.{'in_latest_beta' if channel == 'BETA' else 'in_latest_rel'} = 1"
    return "r.has_rel = 1" if channel == "REL" else None


def _key_order_sql(channel: Channel) -> str:
    ref_col = "r.ref_kind_beta" if channel == "BETA" else "r.ref_kind_rel"
    return f"{ref_col} DESC, r.pair_first_seen_code DESC, r.text_key ASC"


def _sort_key_tuple(
    sort: SearchSort,
    score: float,
    sort_key: int,
    group_rank: int,
    doc_id: int,
    old_doc_id: int,
) -> tuple[float | int, int, int, int]:
    primary: float | int = (
        -score if sort == "relevance" else (-sort_key if sort in _DESC_SORTS else sort_key)
    )
    return (primary, group_rank, doc_id, old_doc_id)


def _validate_text_query(query: m.TextQuery | None, locale: Locale) -> None:
    if query is None:
        return
    if isinstance(query, m.FuzzyQuery):
        _validation.validate_query_operator(query.operator)
        if not query.text.strip():
            raise ValueError("FuzzyQuery.text cannot be blank")
        if len(query.text) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"FuzzyQuery.text cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        return
    if not isinstance(query, m.ExactQuery):
        raise TypeError(
            f"query must be FuzzyQuery, ExactQuery, or None, got {type(query).__name__}"
        )
    if query.case_sensitive and locale == "CHS":
        raise ValueError("case_sensitive=True is only supported for locale='EN'")
    leaves = 0

    def _walk(node: m.ExactExpr, depth: int) -> None:
        nonlocal leaves
        if depth > MAX_EXACT_DEPTH:
            raise ValueError(f"ExactQuery nesting depth cannot exceed {MAX_EXACT_DEPTH}")
        if isinstance(node, m.ExactTerm):
            if _WS_RE.fullmatch(node.text) is not None:
                raise ValueError("ExactTerm.text cannot be blank")
            if len(node.text) > MAX_SEARCH_QUERY_CHARS:
                raise ValueError(
                    f"ExactTerm.text cannot exceed {MAX_SEARCH_QUERY_CHARS} characters"
                )
            leaves += 1
            if leaves > MAX_EXACT_TERMS:
                raise ValueError(f"ExactQuery cannot exceed {MAX_EXACT_TERMS} terms")
            return
        if not isinstance(node, (m.ExactAnd, m.ExactOr)):
            raise TypeError(f"Unsupported ExactExpr node: {type(node).__name__}")
        if not node.clauses:
            raise ValueError(f"{type(node).__name__}.clauses cannot be empty")
        children = node.clauses if isinstance(node, m.ExactOr) else (*node.clauses, *node.exclude)
        for child in children:
            _walk(child, depth + 1)

    _walk(query.expr, 1)


def _strip_required(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not (stripped := value.strip()):
        raise ValueError(f"{name} cannot be empty")
    return stripped


def _validate_filters(
    request: m.TextFilterBase,
    *,
    has_beta: bool,
    has_dialogue: Callable[[Channel], bool],
    locale: Locale | None = None,
) -> _ResolvedTextFilter:
    channel = _validation.validate_channel(request.channel, has_beta=has_beta)
    sec_locale = _validation.validate_secondary_locale(request.secondary_locale, locale)
    for src in request.text_sources:
        _validation.validate_text_source(src)
    _validation.validate_first_seen_kind(request.first_seen_kind)
    if request.changelog is not None:
        _validation.validate_changelog_filter(request.changelog)
    min_code = (
        encode_version(request.first_seen_min) if request.first_seen_min is not None else None
    )
    max_code = (
        encode_version(request.first_seen_max) if request.first_seen_max is not None else None
    )
    if min_code is not None and max_code is not None and min_code > max_code:
        raise ValueError("first_seen_min cannot be greater than first_seen_max")
    if request.changelog is not None and request.include_history:
        raise ValueError("Cannot combine changelog with include_history=True")
    ref_kinds = list(dict.fromkeys(_validation.validate_ref_kind(rk) for rk in request.ref_kinds))
    speaker_name = _strip_required(request.speaker_name, "speaker_name")
    container_vals = (request.collection_id, request.chapter_id, request.activity_id)
    has_dialogue_filter = any(
        val is not None for val in (speaker_name, request.talk_role_id, *container_vals)
    )
    if (has_dialogue_filter or "dialogue" in ref_kinds) and not has_dialogue(channel):
        raise ValueError(f"Dialogue filters are not available on the {channel} channel")
    excel_filename = (
        normalize_excel_name(request.excel_filename) if request.excel_filename is not None else None
    )
    if request.excel_filename is not None and not excel_filename:
        raise ValueError("excel_filename cannot be empty")
    if excel_filename is not None and has_dialogue_filter:
        raise ValueError("Cannot combine excel_filename with dialogue filters")
    if excel_filename is not None and ref_kinds and set(ref_kinds) != {"excel"}:
        raise ValueError("excel_filename can only be combined with ref_kinds=['excel']")
    if has_dialogue_filter and ref_kinds and set(ref_kinds) != {"dialogue"}:
        raise ValueError("Dialogue sub-filters can only be combined with ref_kinds=['dialogue']")
    if speaker_name is not None and request.talk_role_id is not None:
        raise ValueError("Cannot specify both speaker_name and talk_role_id")
    if sum(val is not None for val in container_vals) > 1:
        raise ValueError(
            "Cannot specify more than one of collection_id, chapter_id, and activity_id"
        )
    return _ResolvedTextFilter(
        channel=request.channel,
        include_history=request.include_history,
        text_sources=list(dict.fromkeys(request.text_sources)),
        first_seen_kind=request.first_seen_kind,
        first_seen_min_code=min_code,
        first_seen_max_code=max_code,
        ref_kinds=ref_kinds,
        excel_filename=excel_filename,
        speaker_name=speaker_name,
        talk_role_id=_strip_required(request.talk_role_id, "talk_role_id"),
        collection_id=_strip_required(request.collection_id, "collection_id"),
        chapter_id=request.chapter_id,
        activity_id=request.activity_id,
        secondary_locale=sec_locale,
    )


def _needs_overfetch(resolved_filter: _ResolvedTextFilter, *, is_changelog: bool) -> bool:
    has_speaker = (
        resolved_filter.speaker_ids is not None or resolved_filter.talk_role_id is not None
    )
    has_container = any(
        val is not None
        for val in (
            resolved_filter.collection_id,
            resolved_filter.chapter_id,
            resolved_filter.activity_id,
        )
    )
    has_pair = resolved_filter.first_seen_kind == "pair" and (
        resolved_filter.first_seen_min_code is not None
        or resolved_filter.first_seen_max_code is not None
    )
    has_extra = (
        has_speaker
        or has_container
        or resolved_filter.excel_filename is not None
        or bool(resolved_filter.ref_kinds)
    )
    return (
        (has_pair or has_extra)
        if is_changelog
        else ((has_speaker and has_container) or (has_pair and has_extra))
    )


def _changelog_where(
    channel: Channel,
    change_kind: ChangeKind | None,
    old_doc_id: int | None,
    *,
    locale: Locale | None = None,
) -> tuple[list[str], list[int | str]]:
    conds = ["cl.channel = ?", "cl.locale = ?" if locale is not None else "cl.locale = r.locale"]
    params: list[int | str] = [channel, *(() if locale is None else (LOCALE_TO_CODE[locale],))]
    conds.append("cl.change_kind = ?" if change_kind else "cl.change_kind IN ('added', 'modified')")
    if change_kind is not None:
        params.append(change_kind)
    if old_doc_id is not None:
        conds.append("cl.old_doc_id = ?")
        params.append(old_doc_id)
    return conds, params


def _record_filter_sql(
    resolved_filter: _ResolvedTextFilter, *, include_changelog: bool = True
) -> tuple[str, list[int | str]]:
    clauses, params = list[str](), list[int | str]()
    if (
        presence := _presence_sql(resolved_filter.channel, resolved_filter.include_history)
    ) is not None:
        clauses.append(presence)
    if resolved_filter.first_seen_kind == "pair":
        for operator, code in (
            (">=", resolved_filter.first_seen_min_code),
            ("<=", resolved_filter.first_seen_max_code),
        ):
            if code is not None:
                clauses.append(f"r.pair_first_seen_code {operator} ?")
                params.append(code)
    ref_col = "r.ref_kind_beta" if resolved_filter.channel == "BETA" else "r.ref_kind_rel"
    if resolved_filter.ref_kinds:
        codes = [REF_KIND_TO_CODE[ref_kind] for ref_kind in resolved_filter.ref_kinds]
        placeholders = ",".join("?" for _ in codes)
        clauses.append(f"{ref_col} = ?" if len(codes) == 1 else f"{ref_col} IN ({placeholders})")
        params.extend(codes)
    if resolved_filter.excel_filename is not None:
        excel_ref_cond = "er.in_beta = 1" if resolved_filter.channel == "BETA" else "er.in_rel = 1"
        clauses.append(
            f"{ref_col} = {REF_KIND_EXCEL} AND EXISTS ("
            "SELECT 1 FROM text_excel_refs er JOIN excel_files ef ON ef.file_id = er.file_id "
            f"WHERE er.text_key = r.text_key AND ef.filename = ? AND {excel_ref_cond})"
        )
        params.append(resolved_filter.excel_filename)
    line_clauses, line_params = _sql.dialogue_line_filter_sql(
        resolved_filter, resolved_filter.channel
    )
    if line_clauses:
        line_exists = (
            f"({ref_col} = {REF_KIND_DIALOGUE} AND EXISTS ("
            "SELECT 1 FROM dialogue_lines dl WHERE dl.text_key = r.text_key AND ("
            f"(r.locale = {LOCALE_CHS} AND dl.doc_id_chs = r.doc_id) "
            f"OR (r.locale = {LOCALE_EN} AND dl.doc_id_en = r.doc_id)) "
            f"AND {' AND '.join(line_clauses)}))"
        )
        can_match_subtitle = (
            resolved_filter.speaker_ids is None
            and resolved_filter.talk_role_id is None
            and not resolved_filter.ref_kinds
            and (not resolved_filter.text_sources or "Subtitle" in resolved_filter.text_sources)
        )
        if can_match_subtitle:
            sub_clauses, sub_params = _sql.subtitle_ref_filter_sql(
                resolved_filter, resolved_filter.channel
            )
            sub_exists = (
                f"(r.text_source = {TEXT_SOURCE_SUBTITLE} AND EXISTS ("
                "SELECT 1 FROM quest_subtitles qs "
                "JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id "
                "WHERE qs.channel = ? AND qs.subtitle_key = r.text_key AND ("
                f"(r.locale = {LOCALE_CHS} AND qs.doc_id_chs = r.doc_id) "
                f"OR (r.locale = {LOCALE_EN} AND qs.doc_id_en = r.doc_id)) "
                f"AND {' AND '.join(sub_clauses)}))"
            )
            clauses.append(f"({line_exists} OR {sub_exists})")
            params.extend(line_params)
            params.append(resolved_filter.channel)
            params.extend(sub_params)
        else:
            clauses.append(line_exists)
            params.extend(line_params)
    if include_changelog and resolved_filter.changelog_channel is not None:
        cl_clauses, cl_params = _changelog_where(
            resolved_filter.changelog_channel,
            resolved_filter.changelog_kind,
            resolved_filter.changelog_old_doc_id,
        )
        cl_clauses.append(
            "cl.new_doc_id = r.doc_id AND cl.text_key = r.text_key "
            "AND cl.text_source = r.text_source"
        )
        clauses.append(
            f"EXISTS (SELECT 1 FROM changelog_entries cl WHERE {' AND '.join(cl_clauses)})"
        )
        params.extend(cl_params)
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _run_tantivy(
    searcher: tantivy.Searcher,
    query: tantivy.Query,
    limit: int,
    offset: int,
    order: _SortOrder = (None, None),
    *,
    count: bool = True,
) -> tantivy.SearchResult:
    order_field, order_dir = order
    if order_field is not None and order_dir is not None:
        return searcher.search(
            query,
            limit=limit,
            count=count,
            order_by_field=order_field,
            offset=offset,
            order=order_dir,
        )
    return searcher.search(query, limit=limit, count=count, offset=offset)


def _extract_hits(
    searcher: tantivy.Searcher, result: tantivy.SearchResult
) -> list[tuple[float | int, int]]:
    if not result.hits:
        return []
    doc_ids = searcher.fast_field_values("doc_id", [addr for _, addr in result.hits])
    return [
        (score_or_key, int(doc_id))
        for (score_or_key, _), doc_id in zip(result.hits, doc_ids, strict=True)
        if doc_id is not None
    ]


def _fetch_all_hits(
    searcher: tantivy.Searcher,
    query: tantivy.Query,
    order: _SortOrder = (None, None),
    *,
    init_limit: int = 50_000,
) -> list[tuple[float | int, int]]:
    result = _run_tantivy(searcher, query, init_limit, 0, order)
    total = int(getattr(result, "count", None) or 0)
    if total == 0:
        return []
    if total > init_limit:
        result = _run_tantivy(searcher, query, total, 0, order, count=False)
    return _extract_hits(searcher, result)


class TextService:
    def __init__(
        self,
        *,
        db_conn: SqliteConnectionPool,
        indexes: Mapping[Locale, tantivy.Index],
        version_labels: Mapping[int, str],
        version_spans: Mapping[int, tuple[str, str]],
        has_beta: bool,
        limits: m.QueryLimits = _validation.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._indexes = db_conn, indexes
        self._version_labels, self._version_spans = version_labels, version_spans
        self._has_beta, self._limits = has_beta, limits

    def _index_for(self, locale: Locale) -> tantivy.Index:
        if (index := self._indexes.get(locale)) is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed BundleSearcher")
        return index

    def _version_label(self, code: int) -> str:
        return self._version_labels.get(code, str(code))

    def _version_span(self, span_id: int, channel: Channel) -> str:
        pair = self._version_spans.get(span_id)
        if pair is None:
            return ""
        return pair[0] if channel == "REL" else pair[1]

    def _resolve_speaker_filter(
        self, resolved_filter: _ResolvedTextFilter, locale: Locale
    ) -> _ResolvedTextFilter:
        if resolved_filter.speaker_name is None:
            return resolved_filter
        norm = normalize_for_search(resolved_filter.speaker_name).strip()
        if not norm:
            return msgspec.structs.replace(resolved_filter, speaker_ids=())
        loc_suffix = _validation.locale_suffix(locale)
        flag_col = _sql.channel_flag_col(resolved_filter.channel)
        sql = (
            f"SELECT speaker_id FROM speakers WHERE {flag_col} = 1 AND name_{loc_suffix}_norm = ? "
            "ORDER BY speaker_id ASC"
        )
        with self._db_conn.acquire() as conn:
            speaker_ids = tuple(_validation.as_int(row[0]) for row in conn.execute(sql, (norm,)))
        return msgspec.structs.replace(resolved_filter, speaker_ids=speaker_ids)

    def _distinct_map(
        self, conn: sqlite3.Connection, doc_ids: Sequence[int]
    ) -> dict[int, DistinctTextRow]:
        if not doc_ids:
            return {}
        sql = f"SELECT {_DISTINCT_COLS} FROM distinct_texts d WHERE d.doc_id IN ({{ph}})"
        return {
            _validation.as_int(doc_id): DistinctTextRow(
                doc_id=_validation.as_int(doc_id),
                locale=CODE_TO_LOCALE[_validation.as_int(locale_code)],
                text_source=CODE_TO_TEXT_SOURCE[_validation.as_int(source_code)],
                text=str(text),
                ruby_json=str(ruby_json),
                value_first_seen_code=_validation.as_int(first_seen),
                in_latest_rel=bool(in_rel),
                in_latest_beta=bool(in_beta),
                has_rel=bool(has_rel),
            )
            for (
                doc_id,
                locale_code,
                source_code,
                text,
                ruby_json,
                first_seen,
                in_rel,
                in_beta,
                has_rel,
            ) in _sql.iter_chunked(conn, sql, doc_ids)
        }

    def _count_docs(
        self,
        doc_ids: Sequence[int],
        resolved_filter: _ResolvedTextFilter,
        *,
        locale: Locale | None = None,
    ) -> dict[int, int]:
        if not doc_ids:
            return {}
        unique_ids = sorted(set(doc_ids))
        with self._db_conn.acquire() as conn:
            if (
                resolved_filter.changelog_channel is not None
                and locale is not None
                and len(unique_ids) > _sql.IN_CHUNK_SIZE
            ):
                rec_where, rec_params = _record_filter_sql(resolved_filter, include_changelog=False)
                cl_clauses, cl_params = _changelog_where(
                    resolved_filter.changelog_channel,
                    resolved_filter.changelog_kind,
                    resolved_filter.changelog_old_doc_id,
                    locale=locale,
                )
                sql = (
                    f"SELECT cl.new_doc_id, COUNT(*) FROM changelog_entries cl "
                    f"{_JOIN_CHANGELOG_RECORD} "
                    f"WHERE {' AND '.join(cl_clauses)}{rec_where} GROUP BY cl.new_doc_id"
                )
                allowed = set(unique_ids)
                return {
                    doc_id: _validation.as_int(cnt)
                    for raw_doc_id, cnt in conn.execute(sql, [*cl_params, *rec_params])
                    if (doc_id := _validation.as_int(raw_doc_id)) in allowed
                }
            extra_where, filter_params = _record_filter_sql(resolved_filter)
            sql = (
                f"SELECT r.doc_id, COUNT(*) FROM text_records r "
                f"WHERE r.doc_id IN ({{ph}}){extra_where} GROUP BY r.doc_id"
            )
            return {
                _validation.as_int(doc_id): _validation.as_int(cnt)
                for doc_id, cnt in _sql.iter_chunked(conn, sql, unique_ids, suffix=filter_params)
            }

    def _fetch_pages(
        self,
        conn: sqlite3.Connection,
        doc_ids: Sequence[int],
        resolved_filter: _ResolvedTextFilter,
        *,
        limit: int | None,
        offset: int = 0,
    ) -> dict[int, list[_TextRecordSqlRow]]:
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids or limit == 0:
            return {doc_id: [] for doc_id in unique_ids}
        extra_where, filter_params = _record_filter_sql(resolved_filter)
        order_sql = _key_order_sql(resolved_filter.channel)
        phases = (
            ("",)
            if not resolved_filter.include_history
            else (_BETA_PHASES if resolved_filter.channel == "BETA" else _REL_PHASES)
        )
        out: dict[int, list[_TextRecordSqlRow]] = {}
        for doc_id in unique_ids:
            collected, rem_limit, rem_offset = list[_TextRecordSqlRow](), limit, offset
            for phase_sql in phases:
                if rem_limit is not None and rem_limit <= 0:
                    break
                where_sql = f"r.doc_id = ?{phase_sql}{extra_where}"
                if rem_offset > 0 and len(phases) > 1:
                    cnt_sql = f"SELECT COUNT(*) FROM text_records r WHERE {where_sql}"
                    phase_count = _sql.scalar_int(conn, cnt_sql, [doc_id, *filter_params])
                    if phase_count <= rem_offset:
                        rem_offset -= phase_count
                        continue
                sql = (
                    f"SELECT {_RECORD_COLS} FROM text_records r WHERE {where_sql} "
                    f"ORDER BY {order_sql} LIMIT ? OFFSET ?"
                )
                params: list[object] = [
                    doc_id,
                    *filter_params,
                    -1 if rem_limit is None else rem_limit,
                    rem_offset,
                ]
                rows = _sql.query_structs(conn, _TextRecordSqlRow, sql, params)
                collected.extend(rows)
                rem_offset = 0
                if rem_limit is not None:
                    rem_limit -= len(rows)
            out[doc_id] = collected
        return out

    def _hydrate_secondary(
        self,
        conn: sqlite3.Connection,
        secondary_pairs: Sequence[tuple[TextSource, str]],
        *,
        secondary_locale: Locale,
        channel: Channel,
        changelog_channel: Channel | None,
    ) -> dict[tuple[TextSource, str], m.SecondaryText]:
        if not secondary_pairs:
            return {}
        in_col = "r.in_latest_beta" if channel == "BETA" else "r.in_latest_rel"
        by_source: dict[TextSource, list[str]] = defaultdict(list)
        for source, key in dict.fromkeys(secondary_pairs):
            by_source[source].append(key)
        secondary_sql = (
            "SELECT r.text_key, d.doc_id, d.text, d.ruby_json, "
            "r.span_id, r.pair_first_seen_code FROM text_records r "
            "JOIN distinct_texts d ON d.doc_id = r.doc_id "
            f"WHERE r.text_source = ? AND r.text_key IN ({{ph}}) "
            f"AND r.locale = ? AND {in_col} = 1"
        )
        sec_locale_code = LOCALE_TO_CODE[secondary_locale]
        sec_rows: dict[tuple[TextSource, str], dict[str, object]] = {}
        found_by_source: dict[TextSource, list[str]] = defaultdict(list)
        for source, keys in by_source.items():
            for row in _sql.chunked_dicts(
                conn,
                secondary_sql,
                keys,
                prefix=(TEXT_SOURCE_TO_CODE[source],),
                suffix=(sec_locale_code,),
            ):
                text_key = str(row["text_key"])
                sec_rows[(source, text_key)] = row
                found_by_source[source].append(text_key)

        sec_readable_titles: dict[str, str] = {}
        if sec_readable_keys := found_by_source.get("Readable"):
            is_beta = channel == "BETA"
            title_expr = "COALESCE(title_beta, title_rel)" if is_beta else "title_rel"
            channel_cond = "in_beta = 1" if is_beta else "in_rel = 1"
            readable_sql = (
                f"SELECT text_key, {title_expr} FROM readable_titles "
                f"WHERE locale = ? AND text_key IN ({{ph}}) AND {channel_cond}"
            )
            readable_rows = _sql.iter_chunked(
                conn, readable_sql, sec_readable_keys, prefix=(sec_locale_code,)
            )
            sec_readable_titles = {
                str(text_key): str(title) for text_key, title in readable_rows if title is not None
            }

        sec_changes: dict[tuple[TextSource, str], dict[str, object]] = {}
        old_distinct_map: dict[int, DistinctTextRow] = {}
        if changelog_channel is not None and sec_rows:
            cl_sql = (
                "SELECT text_key, change_kind, old_doc_id, diff_json "
                "FROM changelog_entries "
                "WHERE channel = ? AND locale = ? AND text_source = ? AND text_key IN ({ph})"
            )
            old_doc_ids: list[int] = []
            for source, keys in found_by_source.items():
                for cl_row in _sql.chunked_dicts(
                    conn,
                    cl_sql,
                    keys,
                    prefix=(changelog_channel, sec_locale_code, TEXT_SOURCE_TO_CODE[source]),
                ):
                    text_key = str(cl_row["text_key"])
                    sec_changes[(source, text_key)] = cl_row
                    if cl_row["change_kind"] == "modified" and cl_row["old_doc_id"] is not None:
                        old_doc_ids.append(_validation.as_int(cl_row["old_doc_id"]))
            if old_doc_ids:
                old_distinct_map = self._distinct_map(conn, old_doc_ids)

        out: dict[tuple[TextSource, str], m.SecondaryText] = {}
        for pair_key, row in sec_rows.items():
            change: m.HitChange | None = None
            if (cl_row := sec_changes.get(pair_key)) is not None:
                if cl_row["change_kind"] == "added":
                    change = m.AddedChange()
                elif cl_row["old_doc_id"] is not None:
                    old_doc_id = _validation.as_int(cl_row["old_doc_id"])
                    old_distinct = old_distinct_map.get(old_doc_id)
                    old_rubies = (
                        decode_ruby_annotations(old_distinct.ruby_json)
                        if old_distinct is not None
                        else []
                    )
                    diff_json = str(cl_row["diff_json"])
                    diff = (
                        decode_diff_json(diff_json)
                        if diff_json
                        else (
                            compute_diff_blocks(
                                old_distinct.text, str(row["text"]), locale=secondary_locale
                            )
                            if old_distinct is not None
                            else []
                        )
                    )
                    change = m.ModifiedChange(
                        old_doc_id=old_doc_id, old_rubies=old_rubies, diff=diff
                    )
            out[pair_key] = m.SecondaryText(
                doc_id=_validation.as_int(row["doc_id"]),
                text=str(row["text"]),
                rubies=decode_ruby_annotations(str(row["ruby_json"])),
                version_spans=self._version_span(_validation.as_int(row["span_id"]), channel),
                pair_first_seen=self._version_label(
                    _validation.as_int(row["pair_first_seen_code"])
                ),
                readable_title=(
                    sec_readable_titles.get(pair_key[1]) if pair_key[0] == "Readable" else None
                ),
                change=change,
            )
        return out

    def _hydrate_keys[K](
        self,
        conn: sqlite3.Connection,
        items: Sequence[tuple[K, int]],
        distinct_map: Mapping[int, DistinctTextRow],
        recs_by_item: Mapping[K, list[_TextRecordSqlRow]],
        locale: Locale,
        resolved_filter: _ResolvedTextFilter,
    ) -> dict[K, list[m.HydratedKey]]:
        is_beta = resolved_filter.channel == "BETA"
        allow_dialogue = self._db_conn.has_dialogue(resolved_filter.channel)
        readable_keys: list[str] = []
        excel_keys: list[str] = []
        dialogue_docs: dict[str, int] = {}
        subtitle_docs: dict[str, int] = {}
        secondary_pairs: list[tuple[TextSource, str]] = []
        for item_key, doc_id in items:
            if (distinct := distinct_map.get(doc_id)) is None:
                continue
            for rec in recs_by_item.get(item_key, []):
                in_channel = rec.in_latest_beta if is_beta else rec.in_latest_rel
                if distinct.text_source == "Readable":
                    readable_keys.append(rec.text_key)
                elif distinct.text_source == "TextMap":
                    if in_channel:
                        excel_keys.append(rec.text_key)
                        if allow_dialogue:
                            dialogue_docs[rec.text_key] = rec.doc_id
                elif distinct.text_source == "Subtitle" and allow_dialogue and in_channel:
                    subtitle_docs[rec.text_key] = rec.doc_id
                if resolved_filter.secondary_locale is not None and in_channel:
                    secondary_pairs.append((distinct.text_source, rec.text_key))

        readable_titles: dict[str, str] = {}
        excel_refs: dict[str, list[m.ExcelRef]] = defaultdict(list)
        secondary_map: dict[tuple[TextSource, str], m.SecondaryText] = {}
        dialogue_refs: dict[str, list[m.DialogueLineRef]] = {}
        subtitle_refs: dict[str, list[m.DialogueLineRef]] = {}
        if readable_keys:
            title_expr = "COALESCE(title_beta, title_rel)" if is_beta else "title_rel"
            beta_cond = (
                "(in_beta = 1 OR in_rel = 1)" if resolved_filter.include_history else "in_beta = 1"
            )
            channel_cond = beta_cond if is_beta else "in_rel = 1"
            readable_sql = (
                f"SELECT text_key, {title_expr} FROM readable_titles "
                f"WHERE locale = ? AND text_key IN ({{ph}}) AND {channel_cond}"
            )
            readable_rows = _sql.iter_chunked(
                conn, readable_sql, readable_keys, prefix=(LOCALE_TO_CODE[locale],)
            )
            readable_titles = {
                str(text_key): str(title) for text_key, title in readable_rows if title is not None
            }
        if excel_keys:
            channel_suffix = "beta" if is_beta else "rel"
            excel_sql = (
                f"SELECT er.text_key, ef.filename, er.first_line_{channel_suffix} AS first_line, "
                f"MAX(1, er.match_count_{channel_suffix}) AS match_count FROM text_excel_refs er "
                f"JOIN excel_files ef ON ef.file_id = er.file_id WHERE er.text_key IN ({{ph}}) "
                f"AND er.in_{channel_suffix} = 1 ORDER BY er.text_key ASC, ef.filename ASC"
            )
            for row in _sql.chunked_dicts(conn, excel_sql, excel_keys):
                excel_refs[str(row["text_key"])].append(
                    msgspec.convert(row, m.ExcelRef, strict=False)
                )
        if secondary_pairs and resolved_filter.secondary_locale is not None:
            secondary_map = self._hydrate_secondary(
                conn,
                secondary_pairs,
                secondary_locale=resolved_filter.secondary_locale,
                channel=resolved_filter.channel,
                changelog_channel=resolved_filter.changelog_channel,
            )
        if dialogue_docs:
            dialogue_refs = fetch_dialogue_refs_for_keys(
                conn,
                self._db_conn,
                list(dialogue_docs),
                channel=resolved_filter.channel,
                locale=locale,
                doc_ids_by_key=dialogue_docs,
                resolved_filter=resolved_filter,
            )
        if subtitle_docs:
            subtitle_refs = fetch_subtitle_refs_for_keys(
                conn,
                self._db_conn,
                list(subtitle_docs),
                channel=resolved_filter.channel,
                locale=locale,
                doc_ids_by_key=subtitle_docs,
                resolved_filter=resolved_filter,
            )
        out: dict[K, list[m.HydratedKey]] = {}
        for item_key, doc_id in items:
            if (distinct := distinct_map.get(doc_id)) is None:
                continue
            source, is_textmap = distinct.text_source, distinct.text_source == "TextMap"
            hydrated_list: list[m.HydratedKey] = []
            for rec in recs_by_item.get(item_key, []):
                text_key = rec.text_key
                in_channel = rec.in_latest_beta if is_beta else rec.in_latest_rel
                line_refs = (
                    [*dialogue_refs.get(text_key, ())]
                    if allow_dialogue and is_textmap and in_channel
                    else [*subtitle_refs.get(text_key, ())]
                    if allow_dialogue and source == "Subtitle" and in_channel
                    else []
                )
                hydrated_list.append(
                    m.HydratedKey(
                        text_key=text_key,
                        pair_first_seen=self._version_label(rec.pair_first_seen_code),
                        version_spans=self._version_span(rec.span_id, resolved_filter.channel),
                        in_latest_rel=rec.in_latest_rel,
                        in_latest_beta=rec.in_latest_beta,
                        readable_title=readable_titles.get(text_key)
                        if source == "Readable"
                        else None,
                        excel_refs=[*excel_refs[text_key]] if is_textmap and in_channel else [],
                        secondary=(
                            secondary_map.get((source, text_key))
                            if resolved_filter.secondary_locale is not None and in_channel
                            else None
                        ),
                        dialogue_refs=line_refs,
                    )
                )
            out[item_key] = hydrated_list
        return out

    def _make_hit(
        self,
        distinct: DistinctTextRow,
        score: float,
        key_count: int,
        keys: list[m.HydratedKey],
        request: m.SearchRequest,
        change: m.HitChange | None,
    ) -> m.SearchHit:
        rubies = decode_ruby_annotations(distinct.ruby_json)
        text_highlights, ruby_highlights = compute_highlights(
            distinct.text, rubies, request.query, locale=request.locale
        )
        return m.SearchHit(
            doc_id=distinct.doc_id,
            locale=distinct.locale,
            text_source=distinct.text_source,
            text=distinct.text,
            rubies=rubies,
            score=score,
            value_first_seen=self._version_label(distinct.value_first_seen_code),
            in_latest_rel=distinct.in_latest_rel,
            in_latest_beta=distinct.in_latest_beta,
            total_key_count=key_count,
            keys=keys,
            text_highlights=text_highlights,
            ruby_highlights=ruby_highlights,
            change=change,
        )

    def _hydrate_doc_hits(
        self,
        candidates: Sequence[_DocCandidate],
        counts: Mapping[int, int],
        request: m.SearchRequest,
        resolved_filter: _ResolvedTextFilter,
        change: m.HitChange | None = None,
    ) -> list[m.SearchHit]:
        if not candidates:
            return []
        doc_ids = [doc_id for _, _, doc_id in candidates]
        with self._db_conn.acquire() as conn:
            distinct_map = self._distinct_map(conn, doc_ids)
            pages = self._fetch_pages(conn, doc_ids, resolved_filter, limit=request.key_limit)
            hydrated = self._hydrate_keys(
                conn,
                [(doc_id, doc_id) for doc_id in doc_ids],
                distinct_map,
                pages,
                request.locale,
                resolved_filter,
            )
        return [
            self._make_hit(
                distinct,
                score,
                counts.get(doc_id, 0),
                hydrated.get(doc_id, []),
                request,
                change,
            )
            for score, _, doc_id in candidates
            if (distinct := distinct_map.get(doc_id)) is not None
        ]

    def _hydrate_modified_hits(
        self,
        groups: Sequence[_ModifiedCandidate],
        request: m.SearchRequest,
        resolved_filter: _ResolvedTextFilter,
    ) -> list[m.SearchHit]:
        if not groups:
            return []
        all_ids = [doc_id for group in groups for doc_id in (group.new_doc_id, group.old_doc_id)]
        pairs = list(dict.fromkeys((group.old_doc_id, group.new_doc_id) for group in groups))
        non_history_filter = msgspec.structs.replace(
            resolved_filter,
            include_history=False,
            changelog_channel=resolved_filter.channel,
            changelog_kind="modified",
        )
        rec_where, rec_params = _record_filter_sql(non_history_filter, include_changelog=False)
        order_sql = _key_order_sql(resolved_filter.channel)
        sql = (
            f"SELECT {_RECORD_COLS} FROM changelog_entries cl {_JOIN_CHANGELOG_RECORD} "
            "WHERE cl.channel = ? AND cl.locale = ? AND cl.change_kind = 'modified' "
            f"AND cl.new_doc_id = ? AND cl.old_doc_id = ?{rec_where} "
            f"ORDER BY {order_sql} LIMIT ?"
        )
        key_limit = -1 if request.key_limit is None else request.key_limit
        with self._db_conn.acquire() as conn:
            distinct_map = self._distinct_map(conn, all_ids)
            pages: dict[tuple[int, int], list[_TextRecordSqlRow]] = {}
            for old_doc_id, new_doc_id in pairs:
                pages[(old_doc_id, new_doc_id)] = (
                    []
                    if request.key_limit == 0
                    else _sql.query_structs(
                        conn,
                        _TextRecordSqlRow,
                        sql,
                        [
                            resolved_filter.channel,
                            LOCALE_TO_CODE[request.locale],
                            new_doc_id,
                            old_doc_id,
                            *rec_params,
                            key_limit,
                        ],
                    )
                )
            keys_spec = [
                ((group.old_doc_id, group.new_doc_id), group.new_doc_id) for group in groups
            ]
            hydrated = self._hydrate_keys(
                conn, keys_spec, distinct_map, pages, request.locale, non_history_filter
            )
        hits: list[m.SearchHit] = []
        for group in groups:
            if (new_distinct := distinct_map.get(group.new_doc_id)) is None:
                continue
            old_distinct = distinct_map.get(group.old_doc_id)
            if old_distinct is not None:
                old_rubies = decode_ruby_annotations(old_distinct.ruby_json)
                old_text_hl, old_ruby_hl = compute_highlights(
                    old_distinct.text, old_rubies, request.query, locale=request.locale
                )
            else:
                old_rubies, old_text_hl, old_ruby_hl = [], [], []
            diff = (
                decode_diff_json(group.diff_json)
                if group.diff_json
                else (
                    compute_diff_blocks(old_distinct.text, new_distinct.text, locale=request.locale)
                    if old_distinct
                    else []
                )
            )
            change = m.ModifiedChange(
                old_doc_id=group.old_doc_id,
                old_rubies=old_rubies,
                diff=diff,
                old_text_highlights=old_text_hl,
                old_ruby_highlights=old_ruby_hl,
            )
            keys = hydrated.get((group.old_doc_id, group.new_doc_id), [])
            hits.append(
                self._make_hit(new_distinct, group.score, group.key_count, keys, request, change)
            )
        return hits

    def _search_docs(
        self,
        request: m.SearchRequest,
        resolved_filter: _ResolvedTextFilter,
        sort: SearchSort,
        limit: int | None,
        offset: int,
    ) -> tuple[int, list[_DocCandidate], dict[int, int]]:
        index = self._index_for(request.locale)
        searcher = index.searcher()
        scope = (
            f"{resolved_filter.changelog_channel.lower()}:{resolved_filter.changelog_kind}"
            if resolved_filter.changelog_channel and resolved_filter.changelog_kind
            else None
        )
        tantivy_query = tq.build_search_query(
            index,
            request.query,
            resolved_filter,
            locale=request.locale,
            changelog_scope_token=scope,
        )
        order, is_relevance = tq.SORT_SPECS[sort], sort == "relevance"

        if not _needs_overfetch(
            resolved_filter, is_changelog=resolved_filter.changelog_channel is not None
        ):
            unbounded = limit == 0 or limit is None
            search_result = _run_tantivy(
                searcher,
                tantivy_query,
                1 if unbounded else limit,
                0 if unbounded else offset,
                order,
            )
            total = int(getattr(search_result, "count", None) or 0)
            if unbounded:
                if limit == 0 or total == 0 or offset >= total:
                    return total, [], {}
                if not (offset == 0 and total == 1 and search_result.hits):
                    search_result = _run_tantivy(
                        searcher, tantivy_query, total - offset, offset, order, count=False
                    )
            if not (raw_hits := _extract_hits(searcher, search_result)):
                return total, [], {}
            candidates = [
                (float(val), 0, doc_id) if is_relevance else (0.0, int(val), doc_id)
                for val, doc_id in raw_hits
            ]
            counts = self._count_docs(
                [doc_id for _, _, doc_id in candidates], resolved_filter, locale=request.locale
            )
            page = [cand for cand in candidates if cand[2] in counts]
            return total, page[:limit] if limit is not None else page, counts

        if not (
            raw_hits := _fetch_all_hits(
                searcher,
                tantivy_query,
                (None, None) if limit == 0 else order,
                init_limit=1,
            )
        ):
            return 0, [], {}
        counts = self._count_docs(
            [doc_id for _, doc_id in raw_hits], resolved_filter, locale=request.locale
        )
        if limit == 0:
            return len(counts), [], {}
        valid = [
            (float(val), 0, doc_id) if is_relevance else (0.0, int(val), doc_id)
            for val, doc_id in raw_hits
            if doc_id in counts
        ]
        page = _validation.slice_page(valid, offset, limit)
        return len(valid), page, {doc_id: counts[doc_id] for _, _, doc_id in page}

    def _collect_modified(
        self,
        request: m.SearchRequest,
        resolved_filter: _ResolvedTextFilter,
        sort: SearchSort,
    ) -> list[_ModifiedCandidate]:
        index = self._index_for(request.locale)
        searcher, order = index.searcher(), tq.SORT_SPECS[sort]
        new_scores, old_scores = dict[int, float](), dict[int, float]()
        if request.query is not None:
            scope_token = f"{resolved_filter.channel.lower()}:modified"
            new_query = tq.build_search_query(
                index,
                request.query,
                resolved_filter,
                locale=request.locale,
                changelog_scope_token=scope_token,
            )
            old_query = tq.build_old_changelog_query(
                index, request.query, resolved_filter, locale=request.locale
            )
            new_scores = {
                doc_id: float(score) for score, doc_id in _fetch_all_hits(searcher, new_query)
            }
            old_scores = {
                doc_id: float(score) for score, doc_id in _fetch_all_hits(searcher, old_query)
            }
            if not new_scores and not old_scores:
                return []

        rec_where, rec_params = _record_filter_sql(
            msgspec.structs.replace(resolved_filter, include_history=False),
            include_changelog=False,
        )
        clauses = [
            "cl.channel = ? AND cl.locale = ?",
            "cl.change_kind = 'modified' AND cl.old_doc_id IS NOT NULL",
        ]
        params: list[int | str] = [resolved_filter.channel, LOCALE_TO_CODE[request.locale]]
        if 1 <= len(resolved_filter.text_sources) < 3:
            placeholders = ",".join("?" for _ in resolved_filter.text_sources)
            clauses.append(f"d.text_source IN ({placeholders})")
            params.extend(TEXT_SOURCE_TO_CODE[src] for src in resolved_filter.text_sources)
        if resolved_filter.first_seen_kind == "value":
            for operator, code in (
                (">=", resolved_filter.first_seen_min_code),
                ("<=", resolved_filter.first_seen_max_code),
            ):
                if code is not None:
                    clauses.append(f"d.value_first_seen_code {operator} ?")
                    params.append(code)

        python_filter = False
        if request.query is not None:
            new_ids, old_ids = sorted(new_scores), sorted(old_scores)
            if len(new_ids) + len(old_ids) <= 400:
                or_parts = [
                    f"cl.{col} IN ({','.join('?' for _ in id_list)})"
                    for col, id_list in (("new_doc_id", new_ids), ("old_doc_id", old_ids))
                    if id_list
                ]
                params.extend((*new_ids, *old_ids))
                clauses.append(f"({' OR '.join(or_parts)})")
            else:
                python_filter = True

        sql = (
            "SELECT cl.old_doc_id, cl.new_doc_id, MIN(cl.diff_json), COUNT(*) "
            f"FROM changelog_entries cl JOIN distinct_texts d ON d.doc_id = cl.new_doc_id "
            f"{_JOIN_CHANGELOG_RECORD} WHERE {' AND '.join(clauses)}{rec_where} "
            "GROUP BY cl.old_doc_id, cl.new_doc_id"
        )
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, [*params, *rec_params]).fetchall()
        groups = [
            (old_id, new_id, str(diff_json), _validation.as_int(cnt))
            for raw_old, raw_new, diff_json, cnt in rows
            for old_id, new_id in ((_validation.as_int(raw_old), _validation.as_int(raw_new)),)
            if not python_filter or new_id in new_scores or old_id in old_scores
        ]
        if not groups:
            return []

        sort_keys: dict[int, int] = {}
        if order[0] is not None and order[1] is not None:
            mod_query = tq.build_changelog_scope_query(
                index.schema, channel=resolved_filter.channel, scope="modified"
            )
            mod_hits = _fetch_all_hits(
                searcher, mod_query, order, init_limit=max(len(groups) + 64, 2_048)
            )
            sort_keys = {doc_id: int(key_val) for key_val, doc_id in mod_hits}
        is_relevance = sort == "relevance"
        candidates: list[_ModifiedCandidate] = []
        for old_id, new_id, diff_json, key_count in groups:
            score = (
                max(new_scores.get(new_id, 0.0), old_scores.get(old_id, 0.0))
                if is_relevance
                else 0.0
            )
            candidates.append(
                _ModifiedCandidate(
                    old_id, new_id, diff_json, key_count, score, sort_keys.get(new_id, 0)
                )
            )
        candidates.sort(
            key=lambda cand: _sort_key_tuple(
                sort, cand.score, cand.sort_key, 0, cand.new_doc_id, cand.old_doc_id
            )
        )
        return candidates

    def search(self, request: m.SearchRequest) -> m.SearchResponse:
        _validation.validate_locale(request.locale)
        _validation.validate_limit(request.limit, self._limits.max_search_limit, name="limit")
        _validation.validate_bound(request.offset, self._limits.max_search_offset, name="offset")
        _validation.validate_limit(
            request.key_limit, self._limits.max_search_key_limit, name="key_limit"
        )
        _validate_text_query(request.query, request.locale)
        resolved_filter = _validate_filters(
            request,
            has_beta=self._has_beta,
            has_dialogue=self._db_conn.has_dialogue,
            locale=request.locale,
        )

        is_empty_query = request.query is None
        if request.sort is not None:
            _validation.validate_search_sort(request.sort)
        if request.sort == "relevance" and is_empty_query:
            raise ValueError("sort='relevance' requires a non-empty query")
        self._index_for(request.locale)
        effective_sort: SearchSort = (
            ("newest" if is_empty_query else "relevance") if request.sort is None else request.sort
        )

        def _response(total: int, hits: list[m.SearchHit]) -> m.SearchResponse:
            return m.SearchResponse(
                query=request.query,
                locale=request.locale,
                secondary_locale=resolved_filter.secondary_locale,
                channel=request.channel,
                include_history=request.include_history,
                changelog=request.changelog,
                sort=effective_sort,
                limit=request.limit,
                offset=request.offset,
                key_limit=request.key_limit,
                total=total,
                hits=hits,
            )

        resolved_filter = self._resolve_speaker_filter(resolved_filter, request.locale)
        if resolved_filter.speaker_ids == ():
            return _response(0, [])

        added_filter = msgspec.structs.replace(
            resolved_filter, changelog_channel=request.channel, changelog_kind="added"
        )
        if request.changelog in (None, "added"):
            active_filter = added_filter if request.changelog == "added" else resolved_filter
            total, candidates, counts = self._search_docs(
                request, active_filter, effective_sort, request.limit, request.offset
            )
            change = m.AddedChange() if request.changelog == "added" else None
            return _response(
                total, self._hydrate_doc_hits(candidates, counts, request, active_filter, change)
            )

        modified_groups = self._collect_modified(request, resolved_filter, effective_sort)
        if request.changelog == "modified":
            mod_page = _validation.slice_page(modified_groups, request.offset, request.limit)
            return _response(
                len(modified_groups),
                self._hydrate_modified_hits(mod_page, request, resolved_filter),
            )

        mod_total = len(modified_groups)
        if is_empty_query:
            mod_slice = (
                _validation.slice_page(modified_groups, request.offset, request.limit)
                if request.offset < mod_total
                else []
            )
            add_limit = None if request.limit is None else max(0, request.limit - len(mod_slice))
            add_offset = max(0, request.offset - mod_total)
            add_total, add_candidates, add_counts = self._search_docs(
                request, added_filter, effective_sort, add_limit, add_offset
            )
            mod_hits = self._hydrate_modified_hits(mod_slice, request, resolved_filter)
            add_hits = self._hydrate_doc_hits(
                add_candidates, add_counts, request, added_filter, m.AddedChange()
            )
            return _response(mod_total + add_total, [*mod_hits, *add_hits])

        needed = (
            None
            if request.limit is None
            else (request.offset + request.limit if request.limit else 0)
        )
        add_total, add_candidates, add_counts = self._search_docs(
            request, added_filter, effective_sort, needed, 0
        )
        total = mod_total + add_total
        if request.limit == 0 or total == 0:
            return _response(total, [])

        mod_keyed = [
            (
                _sort_key_tuple(
                    effective_sort,
                    cand.score,
                    cand.sort_key,
                    0,
                    cand.new_doc_id,
                    cand.old_doc_id,
                ),
                cand,
            )
            for cand in modified_groups
        ]
        add_keyed = [
            (
                _sort_key_tuple(effective_sort, score, sort_key, 1, doc_id, 0),
                (score, sort_key, doc_id),
            )
            for score, sort_key, doc_id in add_candidates
        ]
        merged: list[
            tuple[tuple[float | int, int, int, int], _ModifiedCandidate | _DocCandidate]
        ] = [
            *mod_keyed,
            *add_keyed,
        ]
        merged.sort(key=lambda item: item[0])
        entries = [
            entry for _, entry in _validation.slice_page(merged, request.offset, request.limit)
        ]
        mod_hits = self._hydrate_modified_hits(
            [entry for entry in entries if isinstance(entry, _ModifiedCandidate)],
            request,
            resolved_filter,
        )
        add_entries = [entry for entry in entries if not isinstance(entry, _ModifiedCandidate)]
        add_hits = self._hydrate_doc_hits(
            add_entries, add_counts, request, added_filter, m.AddedChange()
        )
        mod_map = {
            (hit.doc_id, hit.change.old_doc_id): hit
            for hit in mod_hits
            if isinstance(hit.change, m.ModifiedChange)
        }
        add_map = {hit.doc_id: hit for hit in add_hits}
        hits: list[m.SearchHit] = []
        for entry in entries:
            hit = (
                mod_map.get((entry.new_doc_id, entry.old_doc_id))
                if isinstance(entry, _ModifiedCandidate)
                else add_map.get(entry[2])
            )
            if hit is not None:
                hits.append(hit)
        return _response(total, hits)

    def doc_keys(self, request: m.DocKeysRequest) -> m.DocKeysResponse:
        if request.locale is not None:
            _validation.validate_locale(request.locale)
        _validation.validate_limit(request.limit, self._limits.max_doc_keys_limit, name="limit")
        _validation.validate_bound(request.offset, self._limits.max_doc_keys_offset, name="offset")
        resolved_filter = _validate_filters(
            request,
            has_beta=self._has_beta,
            has_dialogue=self._db_conn.has_dialogue,
            locale=request.locale,
        )
        if request.change_kind is not None:
            _validation.validate_change_kind(request.change_kind)
            if request.changelog is None:
                raise ValueError("change_kind requires changelog to be set")
        if (
            request.change_kind is not None
            and request.changelog in ("added", "modified")
            and request.change_kind != request.changelog
        ):
            msg = (
                f"change_kind={request.change_kind!r} "
                f"conflicts with changelog={request.changelog!r}"
            )
            raise ValueError(msg)
        if request.old_doc_id is not None:
            if request.changelog not in ("modified", "all"):
                raise ValueError("old_doc_id requires changelog='modified' or 'all'")
            if request.change_kind == "added":
                raise ValueError("Cannot combine old_doc_id with change_kind='added'")

        doc_id = request.doc_id
        empty = m.DocKeysResponse(
            doc_id=doc_id,
            secondary_locale=resolved_filter.secondary_locale,
            limit=request.limit,
            offset=request.offset,
            total=0,
            keys=[],
        )
        with self._db_conn.acquire() as conn:
            distinct_map = self._distinct_map(conn, [doc_id])
        if (distinct := distinct_map.get(doc_id)) is None:
            return empty
        if request.locale is None:
            _validation.validate_secondary_locale(resolved_filter.secondary_locale, distinct.locale)
        if (request.locale is not None and request.locale != distinct.locale) or (
            resolved_filter.text_sources
            and distinct.text_source not in resolved_filter.text_sources
        ):
            return empty
        if resolved_filter.first_seen_kind == "value" and (
            (
                resolved_filter.first_seen_min_code is not None
                and distinct.value_first_seen_code < resolved_filter.first_seen_min_code
            )
            or (
                resolved_filter.first_seen_max_code is not None
                and distinct.value_first_seen_code > resolved_filter.first_seen_max_code
            )
        ):
            return empty
        resolved_filter = self._resolve_speaker_filter(resolved_filter, distinct.locale)
        if resolved_filter.speaker_ids == ():
            return empty
        if request.changelog is not None:
            cl_kind: ChangeKind | None = (
                "modified"
                if request.old_doc_id is not None
                else (
                    request.change_kind
                    or (request.changelog if request.changelog != "all" else None)
                )
            )
            resolved_filter = msgspec.structs.replace(
                resolved_filter,
                changelog_channel=request.channel,
                changelog_kind=cl_kind,
                changelog_old_doc_id=request.old_doc_id,
            )
        totals = self._count_docs([doc_id], resolved_filter)
        if doc_id not in totals:
            return empty
        with self._db_conn.acquire() as conn:
            pages = self._fetch_pages(
                conn, [doc_id], resolved_filter, limit=request.limit, offset=request.offset
            )
            hydrated = self._hydrate_keys(
                conn, [(doc_id, doc_id)], distinct_map, pages, distinct.locale, resolved_filter
            )
        return msgspec.structs.replace(empty, total=totals[doc_id], keys=hydrated.get(doc_id, []))

    def _fetch_history_entries(
        self,
        conn: sqlite3.Connection,
        *,
        locale: Locale,
        text_source: TextSource,
        text_key: str,
        channel: Channel,
    ) -> list[m.KeyHistoryEntry]:
        channel_sql = " AND r.has_rel = 1" if channel == "REL" else ""
        sql = (
            "SELECT d.doc_id, d.text, d.ruby_json, d.value_first_seen_code, "
            "r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta "
            "FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id "
            f"WHERE r.text_source = ? AND r.text_key = ? AND r.locale = ?{channel_sql} "
            "ORDER BY r.pair_first_seen_code ASC, r.doc_id ASC"
        )
        rows = _sql.query_dicts(
            conn, sql, (TEXT_SOURCE_TO_CODE[text_source], text_key, LOCALE_TO_CODE[locale])
        )
        prev_text: str | None = None
        for row in rows:
            text = str(row["text"])
            row["rubies"] = decode_ruby_annotations(str(row["ruby_json"]))
            row["version_spans"] = self._version_span(_validation.as_int(row["span_id"]), channel)
            row["pair_first_seen"] = self._version_label(
                _validation.as_int(row["pair_first_seen_code"])
            )
            row["value_first_seen"] = self._version_label(
                _validation.as_int(row["value_first_seen_code"])
            )
            row["diff_from_prev"] = (
                compute_diff_blocks(prev_text, text, locale=locale) if prev_text is not None else []
            )
            prev_text = text
        rows.reverse()
        return _sql.convert_rows(m.KeyHistoryEntry, rows)

    def history(
        self,
        *,
        locale: Locale,
        text_source: TextSource,
        text_key: str,
        channel: Channel = "REL",
        secondary_locale: Locale | None = None,
    ) -> m.KeyHistoryResponse:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        _validation.validate_locale(locale)
        _validation.validate_text_source(text_source)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        if not (cleaned_key := text_key.strip()):
            raise ValueError("text_key cannot be empty")
        with self._db_conn.acquire() as conn:
            entries = self._fetch_history_entries(
                conn,
                locale=locale,
                text_source=text_source,
                text_key=cleaned_key,
                channel=channel,
            )
            secondary_entries = (
                self._fetch_history_entries(
                    conn,
                    locale=sec_locale,
                    text_source=text_source,
                    text_key=cleaned_key,
                    channel=channel,
                )
                if sec_locale is not None
                else []
            )
        return m.KeyHistoryResponse(
            locale=locale,
            secondary_locale=sec_locale,
            text_source=text_source,
            text_key=cleaned_key,
            channel=channel,
            entries=entries,
            secondary_entries=secondary_entries,
        )

    def lookup_key(
        self,
        text_key: str,
        *,
        locale: Locale,
        text_source: TextSource | None = None,
        channel: Channel = "REL",
        include_history: bool = False,
        secondary_locale: Locale | None = None,
    ) -> m.SearchResponse:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        _validation.validate_locale(locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        if text_source is not None:
            _validation.validate_text_source(text_source)
        if not (cleaned_key := text_key.strip()):
            raise ValueError("text_key cannot be empty")
        sources: tuple[TextSource, ...] = TEXT_SOURCES if text_source is None else (text_source,)
        presence = _presence_sql(channel, include_history)
        presence_sql = f" AND {presence}" if presence is not None else ""
        source_sql = (
            "r.text_source = ?"
            if len(sources) == 1
            else f"r.text_source IN ({','.join('?' for _ in sources)})"
        )
        order_sql = (
            "r.in_latest_beta DESC, r.in_latest_rel DESC, "
            f"r.pair_first_seen_code DESC, {_SOURCE_RANK_SQL}, r.doc_id DESC"
            if channel == "BETA"
            else (
                "r.in_latest_rel DESC, r.pair_first_seen_code DESC, "
                f"{_SOURCE_RANK_SQL}, r.doc_id DESC"
            )
        )
        sql = (
            f"SELECT {_RECORD_COLS} FROM text_records r "
            f"WHERE {source_sql} AND r.text_key = ? AND r.locale = ?{presence_sql} "
            f"ORDER BY {order_sql}"
        )
        resolved_filter = _ResolvedTextFilter(
            channel=channel,
            include_history=include_history,
            text_sources=list(sources),
            first_seen_kind="value",
            first_seen_min_code=None,
            first_seen_max_code=None,
            ref_kinds=[],
            excel_filename=None,
            speaker_name=None,
            talk_role_id=None,
            collection_id=None,
            chapter_id=None,
            activity_id=None,
            secondary_locale=sec_locale,
        )
        hits: list[m.SearchHit] = []
        with self._db_conn.acquire() as conn:
            records = _sql.query_structs(
                conn,
                _TextRecordSqlRow,
                sql,
                [
                    *(TEXT_SOURCE_TO_CODE[src] for src in sources),
                    cleaned_key,
                    LOCALE_TO_CODE[locale],
                ],
            )
            if records:
                distinct_map = self._distinct_map(conn, [rec.doc_id for rec in records])
                hydrated = self._hydrate_keys(
                    conn,
                    [(idx, rec.doc_id) for idx, rec in enumerate(records)],
                    distinct_map,
                    {idx: [rec] for idx, rec in enumerate(records)},
                    locale,
                    resolved_filter,
                )
                for idx, rec in enumerate(records):
                    if (distinct := distinct_map.get(rec.doc_id)) is None:
                        continue
                    hits.append(
                        m.SearchHit(
                            doc_id=distinct.doc_id,
                            locale=distinct.locale,
                            text_source=distinct.text_source,
                            text=distinct.text,
                            rubies=decode_ruby_annotations(distinct.ruby_json),
                            score=0.0,
                            value_first_seen=self._version_label(distinct.value_first_seen_code),
                            in_latest_rel=distinct.in_latest_rel,
                            in_latest_beta=distinct.in_latest_beta,
                            total_key_count=1,
                            keys=hydrated.get(idx, []),
                        )
                    )
        return m.SearchResponse(
            query=None,
            locale=locale,
            secondary_locale=sec_locale,
            channel=channel,
            include_history=include_history,
            changelog=None,
            sort="newest",
            limit=None,
            offset=0,
            key_limit=1,
            total=len(hits),
            hits=hits,
        )

    def find_excel_matching_keys(
        self,
        filename: str,
        query_text: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        max_docs: int = 1_000,
    ) -> tuple[dict[str, float], bool]:
        _validation.validate_channel(channel, has_beta=self._has_beta)
        _validation.validate_locale(locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        cleaned = query_text.strip()
        if not cleaned:
            return {}, False
        if len(cleaned) > MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"query cannot exceed {MAX_SEARCH_QUERY_CHARS} characters")
        norm_name = normalize_excel_name(filename)
        if not norm_name:
            return {}, False
        locales_to_search: tuple[Locale, ...] = (
            (locale, sec_locale) if sec_locale is not None else (locale,)
        )
        doc_scores: dict[int, float] = {}
        capped = False
        fuzzy = m.FuzzyQuery(text=cleaned)
        for loc in locales_to_search:
            index = self._index_for(loc)
            resolved_filter = _ResolvedTextFilter(
                channel=channel,
                include_history=False,
                text_sources=["TextMap"],
                first_seen_kind="value",
                first_seen_min_code=None,
                first_seen_max_code=None,
                ref_kinds=[],
                excel_filename=norm_name,
                speaker_name=None,
                talk_role_id=None,
                collection_id=None,
                chapter_id=None,
                activity_id=None,
                secondary_locale=None,
            )
            tantivy_query = tq.build_search_query(index, fuzzy, resolved_filter, locale=loc)
            searcher = index.searcher()
            result = _run_tantivy(searcher, tantivy_query, max_docs, 0, count=True)
            if int(getattr(result, "count", None) or 0) > max_docs:
                capped = True
            for score, doc_id in _extract_hits(searcher, result):
                score_f = float(score)
                prev = doc_scores.get(doc_id)
                if prev is None or score_f > prev:
                    doc_scores[doc_id] = score_f
        if not doc_scores:
            return {}, capped
        channel_suffix = "beta" if channel == "BETA" else "rel"
        sql = (
            "SELECT text_key, doc_id FROM text_records "
            f"WHERE text_source = {TEXT_SOURCE_TO_CODE['TextMap']} "
            f"AND doc_id IN ({{ph}}) AND in_latest_{channel_suffix} = 1"
        )
        key_scores: dict[str, float] = {}
        with self._db_conn.acquire() as conn:
            for row in _sql.iter_chunked(conn, sql, list(doc_scores)):
                text_key = str(row[0])
                doc_score = doc_scores.get(_validation.as_int(row[1]), 0.0)
                prev = key_scores.get(text_key)
                if prev is None or doc_score > prev:
                    key_scores[text_key] = doc_score
        return key_scores, capped
