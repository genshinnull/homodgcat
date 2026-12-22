from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import (
    BOUNDED_COLLECTION_KINDS,
    Channel,
    CollectionKind,
    Locale,
    QuestFamily,
    is_ascii_int,
)
from homodgcat.query import _series, _sql, _validation
from homodgcat.query import models as m

MAX_AUTOCOMPLETE_QUERY_CHARS = 128
_STR_LIST_DECODER = msgspec.json.Decoder(list[str])
_PREFIXED_COLLECTION_KINDS: frozenset[str] = frozenset(BOUNDED_COLLECTION_KINDS)
_AUTOCOMPLETE_KIND_PRIORITY: dict[str, int] = {
    "anecdote": 0,
    "quest": 1,
    "activity_talk": 2,
    "homeworld": 3,
    "gcg": 4,
    "role_combat": 5,
    "npc": 6,
    "talk_type": 7,
    "global_dialog": 8,
    "reminder": 9,
}


class _NormQuery(NamedTuple):
    lower: str
    norm: str


def _parse_int(text: str, prefix: str = "") -> int | None:
    body = text.removeprefix(prefix) if prefix else text
    if not is_ascii_int(body, allow_negative=True):
        return None
    val = int(body)
    return val if str(val) == body else None


def _parse_prefixed_id(text: str) -> tuple[str, str] | None:
    prefix, sep, body = text.partition(":")
    if not sep:
        return None
    cleaned_prefix = prefix.strip().lower()
    cleaned_body = body.strip()
    if not cleaned_body:
        return None
    if cleaned_prefix in _PREFIXED_COLLECTION_KINDS or cleaned_prefix in {
        "chapter",
        "activity",
        "series",
    }:
        return cleaned_prefix, cleaned_body
    return None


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
        include_series: bool = True,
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
            prefixed = _parse_prefixed_id(norm_query.lower)
            prefixed_coll_kind = (
                prefixed[0]
                if prefixed is not None and prefixed[0] in _PREFIXED_COLLECTION_KINDS
                else None
            )
            prefixed_body = prefixed[1] if prefixed is not None else None
            canonical_coll_id = (
                f"{prefixed_coll_kind}:{prefixed_body}"
                if prefixed_coll_kind is not None and prefixed_body is not None
                else norm_query.lower
            )
            prefixed_source_id = (
                _parse_int(prefixed_body)
                if prefixed_coll_kind is not None and prefixed_body is not None
                else None
            )
            plain_int = _parse_int(norm_query.lower)
            filter_clauses, filter_params = _sql.collection_filter_sql(
                kind, quest_family, prefix="dc."
            )
            filter_clauses.insert(0, "dc.channel = ?")
            filter_params.insert(0, channel)
            if kind is None:
                filter_clauses.append("(dc.kind != 'activity_talk' OR LOWER(dc.collection_id) = ?)")
                filter_params.append(canonical_coll_id)
            id_predicates: list[tuple[str, object | None]] = [
                ("LOWER(dc.collection_id) = ?", canonical_coll_id),
                ("dc.source_id = ?", plain_int),
            ]
            extra_match_clauses: list[str] = []
            extra_match_params: list[object] = []
            if prefixed_coll_kind is not None:
                if prefixed_source_id is not None:
                    extra_match_clauses.append("(dc.kind = ? AND dc.source_id = ?)")
                    extra_match_params.extend((prefixed_coll_kind, prefixed_source_id))
                else:
                    extra_match_clauses.append("INSTR(LOWER(dc.collection_id), ?) = 1")
                    extra_match_params.append(canonical_coll_id)
            match_where, match_params = _match_sql(
                norm_query, (f"dc.title_{loc_suffix}_norm",), id_predicates
            )
            if extra_match_clauses:
                match_where = f"({match_where[1:-1]} OR {' OR '.join(extra_match_clauses)})"
                match_params.extend(extra_match_params)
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
                coll_kind = str(row["collection_kind"])
                source_id = _validation.opt_int(row["source_id"])
                lower_cid = collection_id.lower()
                id_hit = (
                    canonical_coll_id == lower_cid
                    or (source_id is not None and plain_int == source_id)
                    or (
                        prefixed_coll_kind == coll_kind
                        and prefixed_source_id is not None
                        and source_id == prefixed_source_id
                    )
                )
                if id_hit:
                    best_tier: int | None = 0
                elif (
                    prefixed_coll_kind is not None
                    and prefixed_source_id is None
                    and lower_cid.startswith(canonical_coll_id)
                ):
                    best_tier = 2
                else:
                    best_tier = _match_tier(norm_query, row)
                row["match_kind"] = "collection"
                _add_hit(
                    best_tier,
                    _AUTOCOMPLETE_KIND_PRIORITY.get(coll_kind, len(_AUTOCOMPLETE_KIND_PRIORITY)),
                    _validation.as_int(row["sort_order"]),
                    collection_id,
                    row,
                )

            if kind is None:
                ch_id_query = (
                    _parse_int(prefixed_body)
                    if prefixed is not None and prefixed[0] == "chapter" and prefixed_body
                    else plain_int
                )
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
                    (("chapter_id = ?", ch_id_query),),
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
                    id_hit = ch_id_query is not None and chapter_id == ch_id_query
                    tiers = (
                        tier
                        for col in ("norm", "num_norm", "img_norm")
                        if (tier := _match_tier(norm_query, row, col)) is not None
                    )
                    best_tier = 0 if id_hit else min(tiers, default=None)
                    row["match_kind"], row["sort_order"] = "chapter", chapter_id
                    _add_hit(best_tier, 0, chapter_id, f"chapter:{chapter_id}", row)

                should_scan_series = include_series and (
                    prefixed is None or prefixed[0] == "series"
                )
                if should_scan_series:
                    series_id_query = (
                        _parse_int(prefixed_body)
                        if prefixed is not None and prefixed[0] == "series" and prefixed_body
                        else plain_int
                    )
                    target_series_id = (
                        series_id_query
                        if prefixed is not None and prefixed[0] == "series"
                        else None
                    )
                    _, quest_activities = self._db_conn.primary_activity_maps_by_channel[channel]
                    for entry in _series.load_series_catalog(
                        conn,
                        channel=channel,
                        loc_suffix=loc_suffix,
                        series_id=target_series_id,
                        quest_activities=quest_activities,
                    ):
                        if quest_family is not None and quest_family not in entry.quest_families:
                            continue
                        id_hit = series_id_query is not None and entry.series_id == series_id_query
                        title_norm = (
                            normalize_for_search(entry.title).strip() if entry.title else ""
                        )
                        if id_hit:
                            best_tier = 0
                        else:
                            title_tier = _match_tier(norm_query, {"norm": title_norm})
                            if title_tier is not None:
                                best_tier = title_tier
                            elif any(
                                norm_query.norm in q.title_norm
                                for q in entry.quests
                                if quest_family is None or q.quest_family == quest_family
                            ):
                                best_tier = 3
                            else:
                                best_tier = None
                        if best_tier is None:
                            continue
                        primary_family = (
                            quest_family
                            if quest_family is not None
                            else (entry.quest_families[0] if entry.quest_families else None)
                        )
                        _add_hit(
                            best_tier,
                            1,
                            entry.series_id,
                            f"series:{entry.series_id}",
                            {
                                "match_kind": "series",
                                "series_id": entry.series_id,
                                "quest_family": primary_family,
                                "title": entry.title,
                                "sort_order": entry.series_id,
                            },
                        )

            if kind is None and quest_family is None:
                act_id_query = (
                    _parse_int(prefixed_body)
                    if prefixed is not None and prefixed[0] == "activity" and prefixed_body
                    else plain_int
                )
                act_match_where, act_match_params = _match_sql(
                    norm_query,
                    (f"a.name_{loc_suffix}_norm",),
                    (("a.activity_id = ?", act_id_query),),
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
                    id_hit = act_id_query is not None and activity_id == act_id_query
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
