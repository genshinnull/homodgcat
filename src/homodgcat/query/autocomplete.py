from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily, is_ascii_int
from homodgcat.query import _sql, _validation
from homodgcat.query import models as m

MAX_AUTOCOMPLETE_QUERY_CHARS = 128
_STR_LIST_DECODER = msgspec.json.Decoder(list[str])


class _NormQuery(NamedTuple):
    lower: str
    norm: str


def _parse_int(text: str, prefix: str = "") -> int | None:
    body = text.removeprefix(prefix) if prefix else text
    if not is_ascii_int(body, allow_negative=True):
        return None
    val = int(body)
    return val if str(val) == body else None


def _match_sql(
    norm_query: _NormQuery,
    norm_cols: Sequence[str],
    id_predicates: Sequence[tuple[str, object | None]] = (),
) -> tuple[str, list[object]]:
    parts = [clause for clause, val in id_predicates if val is not None]
    params: list[object] = [val for _, val in id_predicates if val is not None]
    for norm_col in norm_cols:
        parts.append(f"INSTR({norm_col}, ?) > 0")
        params.append(norm_query.norm)
    return f"({' OR '.join(parts)})", params


def _match_tier(
    norm_query: _NormQuery, row: Mapping[str, object], column: str = "norm"
) -> int | None:
    norm_val = str(row[column])
    if not norm_val:
        return None
    if norm_val == norm_query.norm:
        return 1
    if norm_val.startswith(norm_query.norm):
        return 2
    if norm_query.norm in norm_val:
        return 3
    return None


def _validate_autocomplete_query(query: str, limit: int | None, max_limit: int | None) -> None:
    _validation.validate_limit(limit, max_limit, name="limit")
    if not query.strip():
        raise ValueError("query must not be empty")
    if len(query) > MAX_AUTOCOMPLETE_QUERY_CHARS:
        raise ValueError(f"query cannot exceed {MAX_AUTOCOMPLETE_QUERY_CHARS} characters")


type _ScoredHit = tuple[tuple[int, int, int, str], m.CollectionSearchHit]


class AutocompleteService:
    def __init__(
        self,
        db_conn: SqliteConnectionPool,
        *,
        limits: m.QueryLimits = _validation.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._limits = db_conn, limits

    def _prepare(self, query: str, limit: int | None, locale: Locale) -> _NormQuery | None:
        _validation.validate_locale(locale)
        _validate_autocomplete_query(query, limit, self._limits.max_autocomplete_limit)
        stripped = query.strip()
        norm = normalize_for_search(stripped).strip() if limit != 0 and stripped else ""
        return _NormQuery(stripped.lower(), norm) if norm else None

    def autocomplete_speakers(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 20,
    ) -> list[m.SpeakerSummary]:
        _validation.validate_channel(channel)
        if (norm_query := self._prepare(query, limit, locale)) is None:
            return []
        loc_suffix, id_int = _validation.locale_suffix(locale), _parse_int(norm_query.lower)
        flag_col = _sql.channel_flag_col(channel)
        ch_suffix = _sql.channel_suffix(channel)
        id_predicates = (
            (
                f"INSTR(talk_role_ids_{ch_suffix}_json, ?) > 0",
                norm_query.lower if id_int is not None else None,
            ),
        )
        where_clause, params = _match_sql(norm_query, (f"name_{loc_suffix}_norm",), id_predicates)
        sql = (
            f"SELECT name_{loc_suffix} AS name, name_{loc_suffix}_norm AS norm, "
            f"talk_role_types_{ch_suffix}_json AS talk_role_types_json, "
            f"talk_role_ids_{ch_suffix}_json AS talk_role_ids_json, "
            f"line_count_{ch_suffix} AS line_count, "
            f"override_line_count_{ch_suffix} AS override_line_count, "
            f"title_line_count_{ch_suffix} AS title_line_count "
            f"FROM speakers WHERE {flag_col} = 1 AND {where_clause}"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, params)
            best_tier_by_name: dict[str, int] = {}
            for row in rows:
                role_ids = _validation.decode_int_list(str(row["talk_role_ids_json"]))
                tier = (
                    0 if id_int is not None and id_int in role_ids else _match_tier(norm_query, row)
                )
                if tier is None:
                    continue
                name = str(row["name"])
                if not name:
                    continue
                prev_tier = best_tier_by_name.get(name)
                best_tier_by_name[name] = tier if prev_tier is None else min(prev_tier, tier)
            if not best_tier_by_name:
                return []
            if id_int is not None:
                sibling_sql = (
                    f"SELECT name_{loc_suffix} AS name, "
                    f"talk_role_types_{ch_suffix}_json AS talk_role_types_json, "
                    f"talk_role_ids_{ch_suffix}_json AS talk_role_ids_json, "
                    f"line_count_{ch_suffix} AS line_count, "
                    f"override_line_count_{ch_suffix} AS override_line_count, "
                    f"title_line_count_{ch_suffix} AS title_line_count FROM speakers "
                    f"WHERE {flag_col} = 1 AND name_{loc_suffix} IN ({{ph}})"
                )
                agg_rows = _sql.chunked_dicts(conn, sibling_sql, sorted(best_tier_by_name))
            else:
                agg_rows = rows
        grouped: dict[str, tuple[int, int, int, set[str], set[int]]] = {}
        for row in agg_rows:
            name = str(row["name"])
            if name not in best_tier_by_name:
                continue
            raw_types = str(row["talk_role_types_json"])
            role_types = _STR_LIST_DECODER.decode(raw_types) if raw_types else []
            role_ids = _validation.decode_int_list(str(row["talk_role_ids_json"]))
            line_count = _validation.as_int(row["line_count"])
            override_count = _validation.as_int(row["override_line_count"])
            title_count = _validation.as_int(row["title_line_count"])
            if (prev := grouped.get(name)) is None:
                grouped[name] = (
                    line_count,
                    override_count,
                    title_count,
                    set(role_types),
                    set(role_ids),
                )
            else:
                prev_ln, prev_ov, prev_ti, types_acc, ids_acc = prev
                types_acc.update(role_types)
                ids_acc.update(role_ids)
                grouped[name] = (
                    prev_ln + line_count,
                    prev_ov + override_count,
                    prev_ti + title_count,
                    types_acc,
                    ids_acc,
                )
        scored = [
            (
                (
                    best_tier_by_name[name],
                    -(line_count + override_count + title_count),
                    -line_count,
                    name,
                ),
                m.SpeakerSummary(
                    name=name,
                    talk_role_types=sorted(role_types),
                    talk_role_ids=sorted(role_ids),
                    line_count=line_count,
                    override_line_count=override_count,
                    title_line_count=title_count,
                ),
            )
            for name, (
                line_count,
                override_count,
                title_count,
                role_types,
                role_ids,
            ) in grouped.items()
        ]
        scored.sort(key=lambda item: item[0])
        return [item[1] for item in _validation.slice_page(scored, 0, limit)]

    def autocomplete_collections(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        limit: int | None = 20,
    ) -> list[m.CollectionSearchHit]:
        _validation.validate_channel(channel)
        if kind is not None:
            _validation.validate_collection_kind(kind)
        if quest_family is not None:
            _validation.validate_quest_family(quest_family)
        if (norm_query := self._prepare(query, limit, locale)) is None:
            return []
        loc_suffix, scored = _validation.locale_suffix(locale), list[_ScoredHit]()

        def _add_hit(
            tier: int | None,
            priority: int,
            sort_order: int,
            tie_key: str,
            row: dict[str, object],
        ) -> None:
            if tier is not None:
                scored.append(
                    (
                        (tier, priority, sort_order, tie_key),
                        msgspec.convert(row, m.CollectionSearchHit, strict=False),
                    )
                )

        with self._db_conn.acquire() as conn:
            filter_clauses, filter_params = _sql.collection_filter_sql(
                kind, quest_family, prefix="dc."
            )
            filter_clauses.insert(0, "dc.channel = ?")
            filter_params.insert(0, channel)
            if kind is None:
                filter_clauses.append("(dc.kind != 'activity_talk' OR LOWER(dc.collection_id) = ?)")
                filter_params.append(norm_query.lower)
            id_predicates = (
                ("LOWER(dc.collection_id) = ?", norm_query.lower),
                ("dc.source_id = ?", _parse_int(norm_query.lower)),
            )
            match_where, match_params = _match_sql(
                norm_query, (f"dc.title_{loc_suffix}_norm",), id_predicates
            )
            where_parts = [*filter_clauses, match_where]
            sql = (
                f"SELECT dc.collection_id, dc.kind AS collection_kind, dc.quest_family, "
                f"dc.sort_order, dc.source_id, dc.title_{loc_suffix} AS title, "
                f"dc.title_{loc_suffix}_norm AS norm, q.chapter_id, "
                f"COALESCE(ch.title_{loc_suffix}, '') AS parent_title "
                "FROM dialogue_collections dc "
                "LEFT JOIN quests q ON q.channel = dc.channel "
                "AND q.collection_id = dc.collection_id "
                "LEFT JOIN chapters ch ON ch.channel = q.channel "
                "AND ch.chapter_id = q.chapter_id "
                f"WHERE {' AND '.join(where_parts)}"
            )
            for row in _sql.query_dicts(conn, sql, [*filter_params, *match_params]):
                collection_id = str(row["collection_id"])
                source_id = _validation.opt_int(row["source_id"])
                id_hit = norm_query.lower == collection_id.lower() or (
                    source_id is not None and norm_query.lower == str(source_id)
                )
                best_tier = 0 if id_hit else _match_tier(norm_query, row)
                row["match_kind"] = "collection"
                _add_hit(
                    best_tier,
                    1 if row["collection_kind"] == "quest" else 0,
                    _validation.as_int(row["sort_order"]),
                    collection_id,
                    row,
                )

            if kind is None:
                ch_clauses: list[str] = ["channel = ?"]
                ch_params: list[object] = [channel]
                if quest_family is not None:
                    ch_clauses.append("quest_family = ?")
                    ch_params.append(quest_family)
                ch_match_where, ch_match_params = _match_sql(
                    norm_query,
                    (
                        f"title_{loc_suffix}_norm",
                        f"num_{loc_suffix}_norm",
                        f"image_title_{loc_suffix}_norm",
                    ),
                    (("chapter_id = ?", _parse_int(norm_query.lower, "chapter:")),),
                )
                ch_clauses.append(ch_match_where)
                ch_sql = (
                    f"SELECT chapter_id, quest_family, num_{loc_suffix} AS num, "
                    f"num_{loc_suffix}_norm AS num_norm, title_{loc_suffix} AS title, "
                    f"title_{loc_suffix}_norm AS norm, "
                    f"image_title_{loc_suffix}_norm AS img_norm FROM chapters "
                    f"WHERE {' AND '.join(ch_clauses)}"
                )
                for row in _sql.query_dicts(conn, ch_sql, [*ch_params, *ch_match_params]):
                    chapter_id = _validation.as_int(row["chapter_id"])
                    id_hit = norm_query.lower in (str(chapter_id), f"chapter:{chapter_id}")
                    tiers = (
                        tier
                        for col in ("norm", "num_norm", "img_norm")
                        if (tier := _match_tier(norm_query, row, col)) is not None
                    )
                    best_tier = 0 if id_hit else min(tiers, default=None)
                    row["match_kind"], row["sort_order"] = "chapter", chapter_id
                    _add_hit(best_tier, 0, chapter_id, f"chapter:{chapter_id}", row)

            if kind is None and quest_family is None:
                act_match_where, act_match_params = _match_sql(
                    norm_query,
                    (f"a.name_{loc_suffix}_norm",),
                    (("a.activity_id = ?", _parse_int(norm_query.lower, "activity:")),),
                )
                act_sql = (
                    f"SELECT a.activity_id, a.name_{loc_suffix} AS title, "
                    f"a.name_{loc_suffix}_norm AS norm, "
                    "EXISTS (SELECT 1 FROM dialogue_collections dc "
                    "WHERE dc.channel = a.channel "
                    "AND dc.collection_id = 'activity_talk:' || a.activity_id "
                    "AND dc.kind = 'activity_talk') AS has_direct "
                    f"FROM activities a WHERE a.channel = ? AND {act_match_where}"
                )
                for row in _sql.query_dicts(conn, act_sql, [channel, *act_match_params]):
                    activity_id = _validation.as_int(row["activity_id"])
                    has_direct = bool(row["has_direct"])
                    direct_cid = f"activity_talk:{activity_id}" if has_direct else None
                    id_hit = norm_query.lower in (str(activity_id), f"activity:{activity_id}")
                    best_tier = 0 if id_hit else _match_tier(norm_query, row)
                    row["match_kind"], row["sort_order"] = "activity", activity_id
                    row["direct_collection_id"] = direct_cid
                    _add_hit(best_tier, 2, activity_id, f"activity:{activity_id}", row)

        scored.sort(key=lambda item: item[0])
        return [item[1] for item in _validation.slice_page(scored, 0, limit)]

    def autocomplete_excel_files(
        self, query: str, *, channel: Channel = "REL", limit: int | None = 20
    ) -> list[str]:
        _validation.validate_channel(channel)
        _validate_autocomplete_query(query, limit, self._limits.max_autocomplete_limit)
        needle = query.strip().casefold().removesuffix(".json")
        if limit == 0 or not needle:
            return []
        channel_col = _sql.channel_flag_col(channel)
        sql = (
            f"SELECT filename, filename_lower FROM excel_files "
            f"WHERE {channel_col} = 1 AND INSTR(filename_lower, ?) > 0"
        )
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, (needle,)).fetchall()
        scored = [
            (
                (
                    0
                    if str(lower_name) == needle
                    else 1
                    if str(lower_name).startswith(needle)
                    else 2,
                    str(filename),
                ),
                str(filename),
            )
            for filename, lower_name in rows
            if needle in str(lower_name)
        ]
        scored.sort(key=lambda item: item[0])
        return [item[1] for item in _validation.slice_page(scored, 0, limit)]
