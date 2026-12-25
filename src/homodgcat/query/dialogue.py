from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Literal

import msgspec

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.models import (
    LOCALE_TO_CODE,
    TEXT_SOURCE_SUBTITLE,
    TEXT_SOURCE_TEXTMAP,
    VOICE_NS_DIALOG,
    VOICE_NS_REMINDER,
    Manifest,
    SpeakerVariantCount,
    StoredConditionBadge,
    decode_condition_badges,
    decode_speaker_variants,
    decode_str_list,
    unbounded_pool_collection_sql,
)
from homodgcat.core.diff import compute_diff_blocks, decode_diff_json
from homodgcat.core.ruby import decode_ruby_annotations
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import (
    BOUNDED_COLLECTION_KINDS,
    COLLECTION_KIND_ORDER,
    QUEST_FAMILY_PRIORITY,
    ChangeKind,
    Channel,
    CollectionKind,
    DialogueChangeFilter,
    DialogueChangelogStatus,
    Locale,
    QuestFamily,
    is_ascii_int,
)
from homodgcat.query import _series, _sql, _validation
from homodgcat.query import models as m
from homodgcat.query.autocomplete import AutocompleteService

_CONVERSATION_COLUMNS = (
    "conversation_id, conv_key AS conversation_key, collection_id, subquest_id, "
    "source_kind, talk_id, talk_type, seq_idx, line_count, "
    "origin_kind, origin_label_chs, origin_label_en, has_dialog_chains, "
    "conds_json"
)
_MAX_SQLITE_INT = (1 << 63) - 1
_SPEAKER_ID_COLUMNS = ("speaker_id", "override_speaker_id", "title_speaker_id")


def _decode_quest_families(raw: object) -> list[QuestFamily]:
    if raw is None:
        return []
    seen = {token.strip() for token in str(raw).split(",") if token.strip()}
    ordered = sorted(
        seen,
        key=lambda fam: QUEST_FAMILY_PRIORITY.get(fam, len(QUEST_FAMILY_PRIORITY)),
    )
    return [msgspec.convert(fam, QuestFamily) for fam in ordered]


def _active_cl_sql(alias: str, loc_suffix: str) -> str:
    return (
        f"({alias}.new_line_count_{loc_suffix} > 0 "
        f"OR {alias}.modified_line_count_{loc_suffix} > 0 "
        f"OR {alias}.redacted_line_count > 0)"
    )


def _collection_summary_from(loc_suffix: str, *, include_changelog_status: bool = False) -> str:
    cl_col = (
        ", CASE WHEN dcc.collection_id IS NULL THEN NULL "
        "WHEN dcc.is_new_collection = 1 THEN 'new' ELSE 'changed' END AS changelog_status "
        if include_changelog_status
        else " "
    )
    cl_join = (
        " LEFT JOIN dialogue_changelog_collections dcc "
        "ON dcc.channel = dc.channel AND dcc.collection_id = dc.collection_id "
        f"AND {_active_cl_sql('dcc', loc_suffix)}"
        if include_changelog_status
        else ""
    )
    return (
        f"SELECT dc.collection_id, dc.kind, dc.quest_family, dc.sort_order, dc.source_id, "
        f"dc.title_{loc_suffix} AS title, dc.desc_{loc_suffix} AS desc, "
        f"q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
        f"ch.title_{loc_suffix} AS chapter_title, "
        "q.quest_tag, q.series, "
        "CASE WHEN q.series IS NOT NULL AND q.series > 0 THEN "
        "(SELECT COUNT(*) FROM quests q_sc "
        "WHERE q_sc.channel = q.channel AND q_sc.series = q.series) "
        "ELSE 0 END AS series_quest_count, "
        "dc.line_count, dc.conversation_count, dc.redacted_line_count, "
        "COALESCE((SELECT COUNT(*) FROM quest_subtitles qs "
        "WHERE qs.channel = dc.channel AND qs.quest_id = q.quest_id), 0) "
        f"AS subtitle_count{cl_col}"
        "FROM dialogue_collections dc "
        "LEFT JOIN quests q ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
        "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id"
        f"{cl_join}"
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _chapter_summary_cols(loc_suffix: str, prefix: str = "") -> str:
    return (
        f"{prefix}chapter_id, {prefix}quest_family, {prefix}chapter_style, {prefix}group_id, "
        f"{prefix}image_title_{loc_suffix} AS image_title, {prefix}num_{loc_suffix} AS num, "
        f"{prefix}title_{loc_suffix} AS title, {prefix}quest_count, "
        f"{prefix}conversation_count, {prefix}line_count, {prefix}redacted_line_count"
    )


def _case_order_sql[K: str](column: str, order: Mapping[K, int]) -> str:
    whens = " ".join(f"WHEN '{key}' THEN {rank}" for key, rank in order.items())
    return f"CASE {column} {whens} ELSE {len(order)} END"


def _jump_kind(kind: object) -> str:
    if kind in BOUNDED_COLLECTION_KINDS:
        return "collection"
    return "conversation" if kind == "talk_type" else "window"


def _compute_dag_annotations(
    node_ids: Sequence[int],
    next_lists: Sequence[list[int]],
    is_choices: Sequence[bool] | None = None,
) -> tuple[list[int], list[list[int]]]:
    node_count = len(node_ids)
    if node_count == 0:
        return [], []
    idx_by_node: dict[int, int] = {}
    for idx, node_id in enumerate(node_ids):
        idx_by_node.setdefault(node_id, idx)
    forward_children: list[list[int]] = [[] for _ in range(node_count)]
    forward_parents: list[list[int]] = [[] for _ in range(node_count)]
    back_edges: list[list[int]] = [[] for _ in range(node_count)]
    for idx, next_ids in enumerate(next_lists):
        seen_forward: set[int] = set()
        for target_id in next_ids:
            if (target_idx := idx_by_node.get(target_id)) is None:
                continue
            if target_idx <= idx:
                back_edges[idx].append(target_id)
            elif target_idx not in seen_forward:
                seen_forward.add(target_idx)
                forward_children[idx].append(target_idx)
                forward_parents[target_idx].append(idx)
    is_exit_sink = [
        (bool(is_choices[idx]) if is_choices is not None else False)
        and not forward_children[idx]
        and not back_edges[idx]
        for idx in range(node_count)
    ]
    spine_child: dict[int, int] = {}
    for idx, children in enumerate(forward_children):
        if len(children) <= 1:
            continue
        non_sink_children = [child for child in children if not is_exit_sink[child]]
        if len(non_sink_children) == 1:
            spine_child[idx] = non_sink_children[0]
    idom: list[int | None] = [None] * node_count
    idom_depth, branch_depth = [0] * node_count, [0] * node_count

    def _lca(left: int | None, right: int | None) -> int | None:
        while left != right:
            if not isinstance(left, int) or not isinstance(right, int):
                return None
            if idom_depth[left] > idom_depth[right]:
                left = idom[left]
            elif idom_depth[right] > idom_depth[left]:
                right = idom[right]
            else:
                left, right = idom[left], idom[right]
        return left

    for idx, preds in enumerate(forward_parents):
        if not preds:
            continue
        dom: int | None = preds[0]
        for pred in preds[1:]:
            if (dom := _lca(dom, pred)) is None:
                break
        idom[idx] = dom
        if dom is not None:
            idom_depth[idx] = idom_depth[dom] + 1
            is_branch = (
                len(preds) == 1 and len(forward_children[dom]) > 1 and spine_child.get(dom) != idx
            )
            branch_depth[idx] = branch_depth[dom] + is_branch
    return branch_depth, back_edges


def _primary_activity(
    db_conn: SqliteConnectionPool,
    collection_id: str,
    quest_id: int | None,
    quest_activity_id: int | None,
    *,
    channel: Channel,
) -> int | None:
    if quest_activity_id is not None:
        return quest_activity_id
    collection_activities, quest_activities = db_conn.primary_activity_maps_by_channel[channel]
    if quest_id is not None and quest_id in quest_activities:
        return quest_activities[quest_id][0]
    return (
        collection_activities[collection_id][0] if collection_id in collection_activities else None
    )


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)


def _dedup_speaker_triple(
    primary: str | None, override: str | None, title: str | None
) -> tuple[str | None, str | None, str | None]:
    if override == primary:
        override = None
    if title in (primary, override):
        title = None
    return primary, override, title


def _fetch_names(
    conn: sqlite3.Connection,
    table: str,
    id_col: str,
    ids: set[int],
    loc_suffix: str,
    *,
    channel: Channel | None = None,
) -> dict[int, str]:
    if not ids:
        return {}
    ch_cond = "channel = ? AND " if channel is not None else ""
    prefix: tuple[object, ...] = (channel,) if channel is not None else ()
    sql = f"SELECT {id_col}, name_{loc_suffix} FROM {table} WHERE {ch_cond}{id_col} IN ({{ph}})"
    return {
        _validation.as_int(row[0]): str(row[1])
        for row in _sql.iter_chunked(conn, sql, sorted(ids), prefix=prefix)
    }


def _fetch_bilingual_names(
    conn: sqlite3.Connection,
    table: str,
    id_col: str,
    ids: set[int],
    loc_suffix: str,
    sec_suffix: str,
    *,
    channel: Channel | None = None,
) -> dict[int, tuple[str, str]]:
    if not ids:
        return {}
    ch_cond = "channel = ? AND " if channel is not None else ""
    prefix: tuple[object, ...] = (channel,) if channel is not None else ()
    sql = (
        f"SELECT {id_col}, name_{loc_suffix}, name_{sec_suffix} "
        f"FROM {table} WHERE {ch_cond}{id_col} IN ({{ph}})"
    )
    return {
        _validation.as_int(row[0]): (str(row[1]), str(row[2]))
        for row in _sql.iter_chunked(conn, sql, sorted(ids), prefix=prefix)
    }


def _fill_speaker_names(
    conn: sqlite3.Connection,
    rows: Sequence[dict[str, object]],
    loc_suffix: str,
    *,
    sec_suffix: str | None = None,
) -> None:
    speaker_ids = {
        _validation.as_int(row[id_key])
        for row in rows
        for id_key in _SPEAKER_ID_COLUMNS
        if row[id_key] is not None
    }
    if sec_suffix is None:
        names = _fetch_names(conn, "speakers", "speaker_id", speaker_ids, loc_suffix)
        for row in rows:
            primary_id = _validation.opt_int(row.get("speaker_id"))
            override_id = _validation.opt_int(row.get("override_speaker_id"))
            title_id = _validation.opt_int(row.get("title_speaker_id"))
            primary, override, title = _dedup_speaker_triple(
                (names.get(primary_id) or None) if primary_id is not None else None,
                (names.get(override_id) or None) if override_id is not None else None,
                (names.get(title_id) or None) if title_id is not None else None,
            )
            row["speaker_name"] = primary
            row["override_speaker_name"] = override
            row["title_speaker_name"] = title
        return
    bilingual = _fetch_bilingual_names(
        conn, "speakers", "speaker_id", speaker_ids, loc_suffix, sec_suffix
    )
    for row in rows:
        primary_id = _validation.opt_int(row.get("speaker_id"))
        override_id = _validation.opt_int(row.get("override_speaker_id"))
        title_id = _validation.opt_int(row.get("title_speaker_id"))
        p_pair = bilingual.get(primary_id) if primary_id is not None else None
        o_pair = bilingual.get(override_id) if override_id is not None else None
        t_pair = bilingual.get(title_id) if title_id is not None else None
        primary, override, title = _dedup_speaker_triple(
            (p_pair[0] or None) if p_pair is not None else None,
            (o_pair[0] or None) if o_pair is not None else None,
            (t_pair[0] or None) if t_pair is not None else None,
        )
        sec_primary, sec_override, sec_title = _dedup_speaker_triple(
            (p_pair[1] or None) if p_pair is not None else None,
            (o_pair[1] or None) if o_pair is not None else None,
            (t_pair[1] or None) if t_pair is not None else None,
        )
        row["speaker_name"] = primary
        row["override_speaker_name"] = override
        row["title_speaker_name"] = title
        row["secondary_speaker_name"] = sec_primary
        row["secondary_override_speaker_name"] = sec_override
        row["secondary_title_speaker_name"] = sec_title


def _partition_items[T](
    items: Sequence[T],
    key_fn: Callable[[T], int | None],
    valid_ids: set[int],
) -> tuple[dict[int, list[T]], list[T]]:
    grouped: dict[int, list[T]] = defaultdict(list)
    unattached: list[T] = []
    for item in items:
        if (group_key := key_fn(item)) is not None and group_key in valid_ids:
            grouped[group_key].append(item)
        else:
            unattached.append(item)
    return grouped, unattached


def _resolve_breakdowns[
    K,
    T: (m.CollectionSpeakerBreakdown, m.ChangelogSpeakerBreakdown),
](
    conn: sqlite3.Connection,
    raw_by_key: Mapping[K, list[tuple[int, int, int, bool, str, str]]],
    loc_suffix: str,
    build_item: Callable[
        [str, int, int, bool, list[m.ResolvedSpeakerVariant], list[m.ResolvedSpeakerVariant]], T
    ],
) -> dict[K, list[T]]:
    if not raw_by_key:
        return {}
    decoded = {
        key: [
            (
                speaker_id,
                count,
                voiced_count,
                is_fallback,
                decode_speaker_variants(override_raw),
                decode_speaker_variants(title_raw),
            )
            for speaker_id, count, voiced_count, is_fallback, override_raw, title_raw in rows
        ]
        for key, rows in raw_by_key.items()
    }
    needed_ids = {
        variant_id
        for items in decoded.values()
        for speaker_id, _, _, _, overrides, titles in items
        for variant_id in (speaker_id, *(variant.speaker_id for variant in (*overrides, *titles)))
    }
    names = _fetch_names(conn, "speakers", "speaker_id", needed_ids, loc_suffix)
    name_lookup = names.get

    def _merge_variants(
        acc: dict[str, int], variants: Sequence[SpeakerVariantCount], primary_name: str
    ) -> None:
        for variant in variants:
            variant_name = name_lookup(variant.speaker_id, "")
            if variant_name and variant_name != primary_name:
                acc[variant_name] = acc.get(variant_name, 0) + variant.line_count

    def _finalize_variants(counts: Mapping[str, int]) -> list[m.ResolvedSpeakerVariant]:
        return [
            m.ResolvedSpeakerVariant(name=variant_name, line_count=line_count)
            for variant_name, line_count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]

    resolved: dict[K, list[T]] = {}
    for key, items in decoded.items():
        merged_counts: dict[str, int] = {}
        merged_voiced: dict[str, int] = {}
        merged_fallback: dict[str, bool] = {}
        merged_overrides: dict[str, dict[str, int]] = defaultdict(dict)
        merged_titles: dict[str, dict[str, int]] = defaultdict(dict)
        for speaker_id, count, voiced_count, is_fallback, overrides, titles in items:
            primary_name = name_lookup(speaker_id, "")
            if not primary_name:
                continue
            merged_counts[primary_name] = merged_counts.get(primary_name, 0) + count
            merged_voiced[primary_name] = merged_voiced.get(primary_name, 0) + voiced_count
            merged_fallback[primary_name] = merged_fallback.get(primary_name, False) or is_fallback
            _merge_variants(merged_overrides[primary_name], overrides, primary_name)
            _merge_variants(merged_titles[primary_name], titles, primary_name)
        final_rows = [
            (
                primary_name,
                total_count,
                merged_voiced.get(primary_name, 0),
                total_count == 0 and merged_fallback.get(primary_name, False),
            )
            for primary_name, total_count in merged_counts.items()
        ]
        final_rows.sort(key=lambda item: (item[3], -item[1], item[0]))
        resolved[key] = [
            build_item(
                primary_name,
                total_count,
                total_voiced,
                is_fallback_final,
                _finalize_variants(merged_overrides.get(primary_name, {})),
                _finalize_variants(merged_titles.get(primary_name, {})),
            )
            for primary_name, total_count, total_voiced, is_fallback_final in final_rows
        ]
    return resolved


def _build_collection_speaker_breakdown(
    name: str,
    line_count: int,
    voiced_line_count: int,
    is_metadata_fallback: bool,
    override_variants: list[m.ResolvedSpeakerVariant],
    title_variants: list[m.ResolvedSpeakerVariant],
) -> m.CollectionSpeakerBreakdown:
    return m.CollectionSpeakerBreakdown(
        name=name,
        line_count=line_count,
        voiced_line_count=voiced_line_count,
        is_metadata_fallback=is_metadata_fallback,
        override_variants=override_variants,
        title_variants=title_variants,
    )


def _build_changelog_speaker_breakdown(
    name: str,
    new_line_count: int,
    new_voiced_line_count: int,
    is_metadata_fallback: bool,
    override_variants: list[m.ResolvedSpeakerVariant],
    title_variants: list[m.ResolvedSpeakerVariant],
) -> m.ChangelogSpeakerBreakdown:
    return m.ChangelogSpeakerBreakdown(
        name=name,
        new_line_count=new_line_count,
        new_voiced_line_count=new_voiced_line_count,
        is_metadata_fallback=is_metadata_fallback,
        override_variants=override_variants,
        title_variants=title_variants,
    )


def _hydrate_text_changes(
    conn: sqlite3.Connection,
    rows: Sequence[dict[str, object]],
    *,
    channel: Channel,
    text_source_code: int,
    locale: Locale,
    sec_locale: Locale | None = None,
) -> None:
    if not rows:
        return
    primary_keys: list[str] = []
    secondary_keys: list[str] = []
    for row in rows:
        text_key = str(row["text_key"])
        if row.get("doc_id") is not None:
            primary_keys.append(text_key)
        if sec_locale is not None and row.get("secondary_doc_id") is not None:
            secondary_keys.append(text_key)

    cl_sql = (
        "SELECT text_key, change_kind, old_doc_id, new_doc_id, diff_json "
        "FROM changelog_entries "
        "WHERE channel = ? AND locale = ? AND text_source = ? AND text_key IN ({ph})"
    )
    primary_cl: dict[str, dict[str, object]] = {}
    secondary_cl: dict[str, dict[str, object]] = {}
    old_doc_ids: set[int] = set()

    if primary_keys:
        for cl_row in _sql.chunked_dicts(
            conn,
            cl_sql,
            primary_keys,
            prefix=(channel, LOCALE_TO_CODE[locale], text_source_code),
        ):
            primary_cl[str(cl_row["text_key"])] = cl_row
            if cl_row["change_kind"] == "modified" and cl_row["old_doc_id"] is not None:
                old_doc_ids.add(_validation.as_int(cl_row["old_doc_id"]))

    if sec_locale is not None and secondary_keys:
        for cl_row in _sql.chunked_dicts(
            conn,
            cl_sql,
            secondary_keys,
            prefix=(channel, LOCALE_TO_CODE[sec_locale], text_source_code),
        ):
            secondary_cl[str(cl_row["text_key"])] = cl_row
            if cl_row["change_kind"] == "modified" and cl_row["old_doc_id"] is not None:
                old_doc_ids.add(_validation.as_int(cl_row["old_doc_id"]))

    old_texts: dict[int, tuple[str, str]] = {}
    if old_doc_ids:
        old_sql = "SELECT doc_id, text, ruby_json FROM distinct_texts WHERE doc_id IN ({ph})"
        for old_id, old_text, old_ruby_json in _sql.iter_chunked(
            conn, old_sql, sorted(old_doc_ids)
        ):
            old_texts[_validation.as_int(old_id)] = (str(old_text), str(old_ruby_json))

    def _build_change(
        cl_row: dict[str, object] | None,
        doc_id: int | None,
        new_text: str,
        target_locale: Locale,
    ) -> m.HitChange | None:
        if cl_row is None or doc_id is None:
            return None
        if _validation.as_int(cl_row["new_doc_id"]) != doc_id:
            return None
        if cl_row["change_kind"] == "added":
            return m.AddedChange()
        if cl_row["old_doc_id"] is None:
            return None
        old_doc_id = _validation.as_int(cl_row["old_doc_id"])
        old_pair = old_texts.get(old_doc_id)
        old_rubies = decode_ruby_annotations(old_pair[1]) if old_pair and old_pair[1] else []
        diff_json = str(cl_row["diff_json"])
        diff = (
            decode_diff_json(diff_json)
            if diff_json
            else (
                compute_diff_blocks(old_pair[0], new_text, locale=target_locale)
                if old_pair is not None
                else []
            )
        )
        return m.ModifiedChange(old_doc_id=old_doc_id, old_rubies=old_rubies, diff=diff)

    for row in rows:
        text_key = str(row["text_key"])
        row["change"] = _build_change(
            primary_cl.get(text_key),
            _validation.opt_int(row.get("doc_id")),
            str(row.get("text", "")),
            locale,
        )
        if sec_locale is not None:
            row["secondary_change"] = _build_change(
                secondary_cl.get(text_key),
                _validation.opt_int(row.get("secondary_doc_id")),
                str(row.get("secondary_text", "")),
                sec_locale,
            )


def _fetch_voice_refs(
    conn: sqlite3.Connection,
    node_keys: Sequence[tuple[int, int]],
    *,
    channel: Channel,
) -> dict[tuple[int, int], list[m.DialogueVoiceRefView]]:
    if not node_keys:
        return {}
    flag_col = _sql.channel_flag_col(channel)
    by_ns: dict[int, set[int]] = defaultdict(set)
    for source_ns, node_id in node_keys:
        by_ns[source_ns].add(node_id)
    result: dict[tuple[int, int], list[m.DialogueVoiceRefView]] = defaultdict(list)
    sql = (
        "SELECT dialog_node_id, source_file, gender "
        "FROM dialogue_voice_refs "
        f"WHERE source_ns = ? AND {flag_col} = 1 AND dialog_node_id IN ({{ph}}) "
        "ORDER BY dialog_node_id ASC, take_idx ASC"
    )
    for source_ns, node_ids in by_ns.items():
        for node_id, source_file, gender in _sql.iter_chunked(
            conn, sql, sorted(node_ids), prefix=(source_ns,)
        ):
            result[(source_ns, _validation.as_int(node_id))].append(
                m.DialogueVoiceRefView(
                    source_file=str(source_file),
                    gender=_validation.as_int(gender),
                )
            )
    return result


def _hydrate_dialogue_line_changes(
    conn: sqlite3.Connection,
    rows: Sequence[dict[str, object]],
    *,
    channel: Channel,
    locale: Locale,
    sec_locale: Locale | None = None,
) -> None:
    if not rows:
        return
    line_ids = [_validation.as_int(row["line_id"]) for row in rows]
    cl_sql = (
        "SELECT line_id, change_kind_chs, change_kind_en, old_doc_id_chs, old_doc_id_en "
        "FROM dialogue_changelog_lines "
        "WHERE channel = ? AND line_id IN ({ph})"
    )
    cl_by_line: dict[int, tuple[str | None, str | None, int | None, int | None]] = {}
    old_doc_ids: set[int] = set()
    loc_suffix = _validation.locale_suffix(locale)
    sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
    for line_id, kind_chs, kind_en, old_chs, old_en in _sql.iter_chunked(
        conn, cl_sql, line_ids, prefix=(channel,)
    ):
        lid = _validation.as_int(line_id)
        k_chs = _opt_str(kind_chs)
        k_en = _opt_str(kind_en)
        o_chs = _validation.opt_int(old_chs)
        o_en = _validation.opt_int(old_en)
        cl_by_line[lid] = (k_chs, k_en, o_chs, o_en)
        if k_chs == "modified" and o_chs is not None and ("chs" in (loc_suffix, sec_suffix)):
            old_doc_ids.add(o_chs)
        if k_en == "modified" and o_en is not None and ("en" in (loc_suffix, sec_suffix)):
            old_doc_ids.add(o_en)

    if not cl_by_line:
        return

    old_texts: dict[int, tuple[str, str]] = {}
    if old_doc_ids:
        old_sql = "SELECT doc_id, text, ruby_json FROM distinct_texts WHERE doc_id IN ({ph})"
        for old_id, old_text, old_ruby_json in _sql.iter_chunked(
            conn, old_sql, sorted(old_doc_ids)
        ):
            old_texts[_validation.as_int(old_id)] = (str(old_text), str(old_ruby_json))

    mod_keys_by_locale: dict[Locale, set[str]] = defaultdict(set)
    for row in rows:
        lid = _validation.as_int(row["line_id"])
        if (entry := cl_by_line.get(lid)) is None:
            continue
        k_chs, k_en, _, _ = entry
        text_key = str(row["text_key"])
        if (k_chs if loc_suffix == "chs" else k_en) == "modified":
            mod_keys_by_locale[locale].add(text_key)
        if sec_locale is not None and (k_chs if sec_suffix == "chs" else k_en) == "modified":
            mod_keys_by_locale[sec_locale].add(text_key)

    cached_diffs: dict[tuple[Locale, str, int, int], str] = {}
    if mod_keys_by_locale:
        diff_sql = (
            "SELECT text_key, old_doc_id, new_doc_id, diff_json "
            "FROM changelog_entries "
            "WHERE channel = ? AND locale = ? AND text_source = ? "
            "AND change_kind = 'modified' AND diff_json != '' AND text_key IN ({ph})"
        )
        for target_loc, keys in mod_keys_by_locale.items():
            for tk, old_id, new_id, diff_json in _sql.iter_chunked(
                conn,
                diff_sql,
                sorted(keys),
                prefix=(channel, LOCALE_TO_CODE[target_loc], TEXT_SOURCE_TEXTMAP),
            ):
                if old_id is not None and new_id is not None and diff_json:
                    cached_diffs[
                        (
                            target_loc,
                            str(tk),
                            _validation.as_int(old_id),
                            _validation.as_int(new_id),
                        )
                    ] = str(diff_json)

    def _build_line_change(
        change_kind: str | None,
        old_doc_id: int | None,
        new_doc_id: int | None,
        text_key: str,
        new_text: str,
        target_locale: Locale,
    ) -> m.HitChange | None:
        if change_kind is None or new_doc_id is None:
            return None
        if change_kind == "added":
            return m.AddedChange()
        if change_kind != "modified" or old_doc_id is None:
            return None
        old_pair = old_texts.get(old_doc_id)
        old_rubies = decode_ruby_annotations(old_pair[1]) if old_pair and old_pair[1] else []
        diff_json = cached_diffs.get((target_locale, text_key, old_doc_id, new_doc_id), "")
        diff = (
            decode_diff_json(diff_json)
            if diff_json
            else (
                compute_diff_blocks(old_pair[0], new_text, locale=target_locale)
                if old_pair is not None
                else []
            )
        )
        return m.ModifiedChange(old_doc_id=old_doc_id, old_rubies=old_rubies, diff=diff)

    for row in rows:
        lid = _validation.as_int(row["line_id"])
        if (entry := cl_by_line.get(lid)) is None:
            continue
        k_chs, k_en, o_chs, o_en = entry
        text_key = str(row["text_key"])
        row["change"] = _build_line_change(
            k_chs if loc_suffix == "chs" else k_en,
            o_chs if loc_suffix == "chs" else o_en,
            _validation.opt_int(row.get("doc_id")),
            text_key,
            str(row.get("text", "")),
            locale,
        )
        if sec_locale is not None:
            row["secondary_change"] = _build_line_change(
                k_chs if sec_suffix == "chs" else k_en,
                o_chs if sec_suffix == "chs" else o_en,
                _validation.opt_int(row.get("secondary_doc_id")),
                text_key,
                str(row.get("secondary_text", "")),
                sec_locale,
            )


def _hydrate_redacted_voice_cues(
    conn: sqlite3.Connection,
    *,
    channel: Channel,
    collection_id: str,
) -> list[m.RedactedVoiceCueView]:
    sql = (
        "SELECT voice_dir, voice_token, voiced_line_count, sample_file "
        "FROM redacted_collection_voice_cues "
        "WHERE channel = ? AND collection_id = ? "
        "ORDER BY seq_idx ASC"
    )
    return _sql.query_structs(conn, m.RedactedVoiceCueView, sql, (channel, collection_id))


def _hydrate_redacted_voice_cues_batch(
    conn: sqlite3.Connection,
    collection_ids: Sequence[str],
    *,
    channel: Channel,
) -> dict[str, list[m.RedactedVoiceCueView]]:
    if not collection_ids:
        return {}
    sql = (
        "SELECT collection_id, voice_dir, voice_token, voiced_line_count, sample_file "
        "FROM redacted_collection_voice_cues "
        "WHERE channel = ? AND collection_id IN ({ph}) "
        "ORDER BY collection_id ASC, seq_idx ASC"
    )
    by_coll: dict[str, list[m.RedactedVoiceCueView]] = defaultdict(list)
    for collection_id, voice_dir, voice_token, voiced_line_count, sample_file in _sql.iter_chunked(
        conn, sql, collection_ids, prefix=(channel,)
    ):
        by_coll[str(collection_id)].append(
            m.RedactedVoiceCueView(
                voice_dir=str(voice_dir),
                voice_token=str(voice_token),
                voiced_line_count=_validation.as_int(voiced_line_count),
                sample_file=str(sample_file),
            )
        )
    return by_coll


def _aggregate_redacted_voice_cues(
    cues_by_collection: Mapping[str, Sequence[m.RedactedVoiceCueView]],
    collection_ids: Sequence[str],
) -> list[m.RedactedVoiceCueView]:
    totals: dict[tuple[str, str], int] = {}
    samples: dict[tuple[str, str], str] = {}
    for cid in dict.fromkeys(collection_ids):
        for cue in cues_by_collection.get(cid, ()):
            key = (cue.voice_dir, cue.voice_token)
            totals[key] = totals.get(key, 0) + cue.voiced_line_count
            if key not in samples or cue.sample_file < samples[key]:
                samples[key] = cue.sample_file
    return [
        m.RedactedVoiceCueView(
            voice_dir=voice_dir,
            voice_token=voice_token,
            voiced_line_count=count,
            sample_file=samples[(voice_dir, voice_token)],
        )
        for (voice_dir, voice_token), count in sorted(
            totals.items(),
            key=lambda item: (-item[1], item[0][0], item[0][1]),
        )
    ]


def _redacted_voiced_counts_by_collection(
    conn: sqlite3.Connection,
    collection_ids: Sequence[str],
    *,
    channel: Channel,
) -> dict[str, int]:
    if not collection_ids:
        return {}
    flag_col = _sql.channel_flag_col(channel)
    sql = (
        "SELECT sub.collection_id, COUNT(*) "
        "FROM ("
        "SELECT DISTINCT rt.collection_id, rl.source_ns, rl.dialog_node_id "
        "FROM redacted_talks rt "
        "JOIN redacted_lines rl ON rl.redacted_talk_id = rt.redacted_talk_id "
        "JOIN dialogue_voice_refs vr ON vr.source_ns = rl.source_ns "
        f"AND vr.dialog_node_id = rl.dialog_node_id AND vr.{flag_col} = 1 "
        "WHERE rt.channel = ? AND rt.collection_id IN ({ph})"
        ") sub GROUP BY sub.collection_id"
    )
    return {
        str(cid): _validation.as_int(cnt)
        for cid, cnt in _sql.iter_chunked(conn, sql, collection_ids, prefix=(channel,))
    }


def _enrich_chapter_rows(
    conn: sqlite3.Connection,
    rows: Sequence[dict[str, object]],
    loc_suffix: str,
    *,
    channel: Channel,
) -> None:
    if not rows:
        return
    chapter_ids = [_validation.as_int(row["chapter_id"]) for row in rows]
    quest_sql = (
        f"SELECT q.chapter_id, q.collection_id, dc.title_{loc_suffix} AS title, "
        "q.series, dc.redacted_line_count "
        "FROM quests q "
        "JOIN dialogue_collections dc ON dc.channel = q.channel "
        "AND dc.collection_id = q.collection_id "
        "WHERE q.channel = ? AND q.chapter_id IN ({ph}) "
        "ORDER BY q.chapter_id ASC, q.chapter_seq_idx ASC, q.quest_id ASC"
    )
    titles_by_ch: dict[int, list[str]] = defaultdict(list)
    seen_titles_by_ch: dict[int, set[str]] = defaultdict(set)
    raw_series_by_ch: dict[int, set[int]] = defaultdict(set)
    candidate_series: set[int] = set()
    redacted_cids_by_ch: dict[int, list[str]] = defaultdict(list)
    all_redacted_cids: list[str] = []
    for ch_id, coll_id, raw_title, raw_series, red_lines in _sql.iter_chunked(
        conn, quest_sql, chapter_ids, prefix=(channel,)
    ):
        cid = _validation.as_int(ch_id)
        title_str = str(raw_title).strip()
        if title_str and title_str not in seen_titles_by_ch[cid]:
            seen_titles_by_ch[cid].add(title_str)
            titles_by_ch[cid].append(title_str)
        series_val = _validation.opt_int(raw_series)
        if series_val is not None and series_val > 0:
            raw_series_by_ch[cid].add(series_val)
            candidate_series.add(series_val)
        if _validation.as_int(red_lines) > 0:
            coll_str = str(coll_id)
            redacted_cids_by_ch[cid].append(coll_str)
            all_redacted_cids.append(coll_str)

    multi_series: set[int] = set()
    if candidate_series:
        series_cnt_sql = (
            "SELECT series FROM quests "
            "WHERE channel = ? AND series IN ({ph}) "
            "GROUP BY series HAVING COUNT(*) >= 2"
        )
        for (series_val,) in _sql.iter_chunked(
            conn, series_cnt_sql, sorted(candidate_series), prefix=(channel,)
        ):
            multi_series.add(_validation.as_int(series_val))

    voiced_by_coll = _redacted_voiced_counts_by_collection(conn, all_redacted_cids, channel=channel)
    for row in rows:
        cid = _validation.as_int(row["chapter_id"])
        row["quest_titles"] = titles_by_ch.get(cid, [])
        row["series_ids"] = sorted(raw_series_by_ch.get(cid, set()) & multi_series)
        row["redacted_voiced_line_count"] = sum(
            voiced_by_coll.get(coll_id, 0) for coll_id in redacted_cids_by_ch.get(cid, ())
        )


def _select_primary_quest_title(quest_titles: object) -> str:
    if not isinstance(quest_titles, list) or not quest_titles:
        return ""
    cleaned = [str(item).strip() for item in quest_titles if str(item).strip()]
    for title in cleaned:
        if "$HIDDEN" not in title and "$UNRELEASED" not in title:
            return title
    return cleaned[0] if cleaned else ""


def _build_sibling_chapters(
    conn: sqlite3.Connection,
    chapter: m.ChapterSummary,
    series_ids: Sequence[int],
    loc_suffix: str,
    *,
    channel: Channel,
) -> tuple[list[m.ChapterSiblingRef], Literal["group", "series"] | None, int | None]:
    sib_rows: list[dict[str, object]] = []
    relation: Literal["group", "series"] | None = None
    group_id: int | None = None
    group_ch_ids: set[int] = set()

    if chapter.group_id is not None:
        sib_rows = _sql.query_dicts(
            conn,
            f"SELECT {_chapter_summary_cols(loc_suffix)}, num_chs AS _num_chs "
            "FROM chapters WHERE channel = ? AND group_id = ? ORDER BY chapter_id ASC",
            (channel, chapter.group_id),
        )
        if len(sib_rows) >= 2:
            relation = "group"
            group_id = chapter.group_id
            group_ch_ids = {_validation.as_int(r["chapter_id"]) for r in sib_rows}
        else:
            sib_rows = []

    if series_ids:
        for sid in series_ids:
            ch_ids = [
                _validation.as_int(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT chapter_id FROM quests "
                    "WHERE channel = ? AND series = ? AND chapter_id IS NOT NULL "
                    "ORDER BY chapter_id ASC",
                    (channel, sid),
                )
            ]
            ch_id_set = set(ch_ids)
            if len(ch_ids) < 2:
                continue
            if sib_rows and not (ch_id_set > group_ch_ids):
                continue
            candidate_rows = _sql.chunked_dicts(
                conn,
                f"SELECT {_chapter_summary_cols(loc_suffix)}, num_chs AS _num_chs "
                "FROM chapters WHERE channel = ? AND chapter_id IN ({ph}) "
                "ORDER BY chapter_id ASC",
                ch_ids,
                prefix=(channel,),
            )
            if len(candidate_rows) >= 2 and (not sib_rows or len(candidate_rows) > len(sib_rows)):
                sib_rows = candidate_rows
                relation = "series"
                group_id = None
                break

    if len(sib_rows) < 2 or relation is None:
        return [], None, None

    ordered = _series.order_chapter_rows(sib_rows)
    _enrich_chapter_rows(conn, ordered, loc_suffix, channel=channel)
    refs: list[m.ChapterSiblingRef] = []
    for row in ordered:
        primary_title = _select_primary_quest_title(row.get("quest_titles"))
        refs.append(
            m.ChapterSiblingRef(
                chapter_id=_validation.as_int(row["chapter_id"]),
                quest_family=msgspec.convert(row["quest_family"], QuestFamily),
                num=str(row["num"]),
                title=str(row["title"]),
                primary_quest_title=primary_title,
                quest_count=_validation.as_int(row["quest_count"]),
                line_count=_validation.as_int(row["line_count"]),
                redacted_line_count=_validation.as_int(row["redacted_line_count"]),
                redacted_voiced_line_count=_validation.as_int(row["redacted_voiced_line_count"]),
            )
        )
    return refs, relation, group_id


def _hydrate_redacted_talks(
    conn: sqlite3.Connection,
    *,
    channel: Channel,
    collection_id: str,
    loc_suffix: str,
    sec_suffix: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[m.RedactedTalkView]:
    if limit == 0:
        return []
    talk_sql = (
        "SELECT redacted_talk_id, collection_id, seq_idx, subquest_id, source_kind, "
        "talk_id, line_count, voiced_line_count, has_unredacted_speakers, "
        f"metadata_speakers_{loc_suffix}_json AS metadata_speakers_json "
        "FROM redacted_talks "
        "WHERE channel = ? AND collection_id = ? "
        "ORDER BY seq_idx ASC, redacted_talk_id ASC"
    )
    talk_params: list[object] = [channel, collection_id]
    if limit is not None or offset > 0:
        talk_sql += " LIMIT ? OFFSET ?"
        talk_params.extend((-1 if limit is None else limit, offset))
    talk_rows = _sql.query_dicts(conn, talk_sql, talk_params)
    if not talk_rows:
        return []
    talk_ids = [_validation.as_int(row["redacted_talk_id"]) for row in talk_rows]
    sec_speaker_col = (
        f", speaker_{sec_suffix} AS secondary_speaker_name" if sec_suffix is not None else ""
    )
    line_sql = (
        f"SELECT redacted_talk_id, seq_idx, source_ns, dialog_node_id, text_key, "
        f"next_dialog_ids_json, speaker_{loc_suffix} AS speaker_name{sec_speaker_col} "
        "FROM redacted_lines "
        "WHERE redacted_talk_id IN ({ph}) "
        "ORDER BY redacted_talk_id ASC, seq_idx ASC"
    )
    line_rows = _sql.chunked_dicts(conn, line_sql, talk_ids)
    voice_keys = [
        (_validation.as_int(row["source_ns"]), _validation.as_int(row["dialog_node_id"]))
        for row in line_rows
    ]
    voice_map = _fetch_voice_refs(conn, voice_keys, channel=channel)
    by_talk: dict[int, list[dict[str, object]]] = defaultdict(list)
    for row in line_rows:
        tid = _validation.as_int(row["redacted_talk_id"])
        ns = _validation.as_int(row["source_ns"])
        nid = _validation.as_int(row["dialog_node_id"])
        row["speaker_name"] = str(row["speaker_name"]) or None
        if sec_suffix is not None:
            row["secondary_speaker_name"] = str(row["secondary_speaker_name"]) or None
        row["voices"] = voice_map.get((ns, nid), [])
        by_talk[tid].append(row)

    lines_map: dict[int, list[m.RedactedLineView]] = {}
    for tid, rows in by_talk.items():
        node_ids = [_validation.as_int(row["dialog_node_id"]) for row in rows]
        next_lists = [
            [node_id + 1] if raw == "+" else _validation.decode_int_list(raw)
            for node_id, row in zip(node_ids, rows, strict=True)
            for raw in (str(row["next_dialog_ids_json"]),)
        ]
        depths, back_edges = _compute_dag_annotations(node_ids, next_lists)
        for row, next_ids, depth, backs in zip(rows, next_lists, depths, back_edges, strict=True):
            row["next_dialog_ids"] = next_ids
            row["branch_depth"] = depth
            row["back_edge_ids"] = backs
        lines_map[tid] = _sql.convert_rows(m.RedactedLineView, rows)

    for talk_row in talk_rows:
        tid = _validation.as_int(talk_row["redacted_talk_id"])
        has_unredacted = bool(talk_row["has_unredacted_speakers"])
        talk_row["has_unredacted_speakers"] = has_unredacted
        raw_meta = str(talk_row.get("metadata_speakers_json") or "")
        talk_row["metadata_speakers"] = (
            [] if has_unredacted or not raw_meta else decode_str_list(raw_meta)
        )
        talk_row["lines"] = lines_map.get(tid, [])
    return _sql.convert_rows(m.RedactedTalkView, talk_rows)


def _hydrate_condition_badges(
    conn: sqlite3.Connection,
    conv_rows: Sequence[Mapping[str, object]],
    loc_suffix: str,
    *,
    channel: Channel,
) -> dict[int, list[m.ConditionBadgeView]]:
    decoded_by_conv: dict[int, tuple[StoredConditionBadge, ...]] = {}
    quest_ids: set[int] = set()
    for row in conv_rows:
        raw_conds = str(row.get("conds_json") or "")
        if not raw_conds:
            continue
        badges = decode_condition_badges(raw_conds)
        if not badges:
            continue
        cid = _validation.as_int(row["conversation_id"])
        decoded_by_conv[cid] = badges
        for badge in badges:
            if badge.quest_id is not None:
                quest_ids.add(badge.quest_id)
    if not decoded_by_conv:
        return {}
    quest_titles: dict[int, str] = {}
    if quest_ids:
        quest_cids = [f"quest:{qid}" for qid in sorted(quest_ids)]
        title_sql = (
            f"SELECT collection_id, title_{loc_suffix} FROM dialogue_collections "
            "WHERE channel = ? AND collection_id IN ({ph})"
        )
        for coll_id, title in _sql.iter_chunked(conn, title_sql, quest_cids, prefix=(channel,)):
            title_str = str(title)
            if title_str:
                raw_id = str(coll_id).removeprefix("quest:")
                if is_ascii_int(raw_id):
                    quest_titles[int(raw_id)] = title_str
    result: dict[int, list[m.ConditionBadgeView]] = {}
    for cid, badges in decoded_by_conv.items():
        views: list[m.ConditionBadgeView] = []
        for badge in badges:
            raw_lbl = badge.label_chs if loc_suffix == "chs" else badge.label_en
            views.append(
                m.ConditionBadgeView(
                    kind=badge.kind,
                    quest_id=badge.quest_id,
                    quest_title=(
                        quest_titles.get(badge.quest_id) if badge.quest_id is not None else None
                    ),
                    level=badge.level,
                    label=raw_lbl or None,
                )
            )
        result[cid] = views
    return result


def _hydrate_conversations(
    conn: sqlite3.Connection,
    conv_rows: list[dict[str, object]],
    loc_suffix: str,
    talk_role_types: Mapping[int, str],
    *,
    channel: Channel,
    sec_suffix: str | None = None,
    include_changes: bool = False,
    locale: Locale = "CHS",
    sec_locale: Locale | None = None,
) -> list[m.ConversationView]:
    conv_ids = [_validation.as_int(row["conversation_id"]) for row in conv_rows]
    if not conv_ids:
        return []
    key_by_id = {
        _validation.as_int(row["conversation_id"]): str(row["conversation_key"])
        for row in conv_rows
    }
    ns_by_conv_id = {
        _validation.as_int(row["conversation_id"]): (
            VOICE_NS_REMINDER if str(row["source_kind"]) == "reminder" else VOICE_NS_DIALOG
        )
        for row in conv_rows
    }
    flag_col = _sql.channel_flag_col(channel)
    sec_cols = (
        f"dl.doc_id_{sec_suffix} AS secondary_doc_id, "
        "COALESCE(d2.text, '') AS secondary_text, d2.ruby_json AS secondary_ruby_json, "
        if sec_suffix is not None
        else ""
    )
    sec_join = (
        f"LEFT JOIN distinct_texts d2 ON d2.doc_id = dl.doc_id_{sec_suffix} "
        if sec_suffix is not None
        else ""
    )
    sql = (
        f"SELECT dl.line_id, dl.conversation_id, dl.collection_id, dl.seq_idx, "
        f"dl.dialog_node_id, dl.text_key, dl.doc_id_{loc_suffix} AS doc_id, "
        f"COALESCE(d.text, '') AS text, d.ruby_json, {sec_cols}"
        "dl.speaker_id, dl.override_speaker_id, "
        "dl.title_speaker_id, dl.talk_role_type_id, dl.talk_role_id, dl.is_choice, "
        "dl.next_dialog_ids_json FROM dialogue_lines dl "
        f"LEFT JOIN distinct_texts d ON d.doc_id = dl.doc_id_{loc_suffix} "
        f"{sec_join}"
        f"WHERE dl.conversation_id IN ({{ph}}) AND dl.{flag_col} = 1 "
        "ORDER BY dl.conversation_id ASC, dl.seq_idx ASC, dl.line_id ASC"
    )
    line_rows = _sql.chunked_dicts(conn, sql, conv_ids)
    _fill_speaker_names(conn, line_rows, loc_suffix, sec_suffix=sec_suffix)
    if include_changes:
        _hydrate_dialogue_line_changes(
            conn,
            line_rows,
            channel=channel,
            locale=locale,
            sec_locale=sec_locale,
        )
    voice_keys = [
        (
            ns_by_conv_id[_validation.as_int(row["conversation_id"])],
            _validation.as_int(row["dialog_node_id"]),
        )
        for row in line_rows
    ]
    voice_map = _fetch_voice_refs(conn, voice_keys, channel=channel)
    by_conv: dict[int, list[dict[str, object]]] = defaultdict(list)
    for row in line_rows:
        cid = _validation.as_int(row["conversation_id"])
        row["conversation_key"] = key_by_id[cid]
        rt_id = _validation.opt_int(row["talk_role_type_id"])
        row["talk_role_type"] = talk_role_types.get(rt_id) if rt_id is not None else None
        row["voices"] = voice_map.get(
            (ns_by_conv_id[cid], _validation.as_int(row["dialog_node_id"])), []
        )
        by_conv[cid].append(row)
    lines_map: dict[int, list[m.DialogueLineView]] = {}
    for conv_id, rows in by_conv.items():
        node_ids = [_validation.as_int(row["dialog_node_id"]) for row in rows]
        is_choices = [bool(row["is_choice"]) for row in rows]
        next_lists = [
            [node_id + 1] if raw == "+" else _validation.decode_int_list(raw)
            for node_id, row in zip(node_ids, rows, strict=True)
            for raw in (str(row["next_dialog_ids_json"]),)
        ]
        depths, back_edges = _compute_dag_annotations(node_ids, next_lists, is_choices)
        for row, next_ids, depth, backs in zip(rows, next_lists, depths, back_edges, strict=True):
            row["rubies"] = (
                decode_ruby_annotations(str(row["ruby_json"])) if row["ruby_json"] else []
            )
            row["next_dialog_ids"], row["branch_depth"], row["back_edge_ids"] = (
                next_ids,
                depth,
                backs,
            )
            if sec_suffix is not None:
                sec_change = row.get("secondary_change")
                row["secondary"] = m.DialogueLineSecondary(
                    doc_id=_validation.opt_int(row["secondary_doc_id"]),
                    text=str(row["secondary_text"]),
                    rubies=(
                        decode_ruby_annotations(str(row["secondary_ruby_json"]))
                        if row["secondary_ruby_json"]
                        else []
                    ),
                    speaker_name=_opt_str(row["secondary_speaker_name"]),
                    override_speaker_name=_opt_str(row["secondary_override_speaker_name"]),
                    title_speaker_name=_opt_str(row["secondary_title_speaker_name"]),
                    change=sec_change
                    if isinstance(sec_change, (m.AddedChange, m.ModifiedChange))
                    else None,
                )
        lines_map[conv_id] = _sql.convert_rows(m.DialogueLineView, rows)
    conds_map = _hydrate_condition_badges(conn, conv_rows, loc_suffix, channel=channel)
    origin_label_col = f"origin_label_{loc_suffix}"
    for row in conv_rows:
        cid = _validation.as_int(row["conversation_id"])
        row["lines"] = lines_map.get(cid, [])
        row["origin_label"] = str(row.get(origin_label_col) or "") or None
        row["has_dialog_chains"] = bool(row.get("has_dialog_chains"))
        row["conditions"] = conds_map.get(cid, [])
    return _sql.convert_rows(m.ConversationView, conv_rows)


def _hydrate_quest_subtitles(
    conn: sqlite3.Connection,
    quest_id: int,
    loc_suffix: str,
    *,
    channel: Channel,
    sec_suffix: str | None = None,
    include_changes: bool = False,
    locale: Locale = "CHS",
    sec_locale: Locale | None = None,
) -> list[m.SubtitleView]:
    sec_cols = (
        f", qs.doc_id_{sec_suffix} AS secondary_doc_id, COALESCE(d2.text, '') AS secondary_text"
        if sec_suffix is not None
        else ""
    )
    sec_join = (
        f"LEFT JOIN distinct_texts d2 ON d2.doc_id = qs.doc_id_{sec_suffix} "
        if sec_suffix is not None
        else ""
    )
    sql = (
        f"SELECT qs.cutscene_id, qs.subquest_id, qs.subtitle_key AS text_key, "
        f"qs.doc_id_{loc_suffix} AS doc_id, COALESCE(d.text, '') AS text, "
        f"qs.after_conv_seq_idx{sec_cols} "
        "FROM quest_subtitles qs "
        f"LEFT JOIN distinct_texts d ON d.doc_id = qs.doc_id_{loc_suffix} "
        f"{sec_join}"
        "WHERE qs.channel = ? AND qs.quest_id = ? "
        "ORDER BY qs.seq_idx ASC, qs.cutscene_id ASC, qs.subtitle_key ASC"
    )
    rows = _sql.query_dicts(conn, sql, (channel, quest_id))
    if include_changes:
        _hydrate_text_changes(
            conn,
            rows,
            channel=channel,
            text_source_code=TEXT_SOURCE_SUBTITLE,
            locale=locale,
            sec_locale=sec_locale,
        )
    if sec_suffix is not None:
        for row in rows:
            sec_change = row.get("secondary_change")
            row["secondary"] = m.SubtitleSecondary(
                doc_id=_validation.opt_int(row["secondary_doc_id"]),
                text=str(row["secondary_text"]),
                change=sec_change
                if isinstance(sec_change, (m.AddedChange, m.ModifiedChange))
                else None,
            )
    return _sql.convert_rows(m.SubtitleView, rows)


def _fill_activity_titles(
    conn: sqlite3.Connection,
    db_conn: SqliteConnectionPool,
    rows: Sequence[dict[str, object]],
    loc_suffix: str,
    *,
    channel: Channel,
    sec_suffix: str | None = None,
) -> None:
    activity_ids: set[int] = set()
    for row in rows:
        quest_id = (
            _validation.opt_int(row.get("source_id"))
            if row.get("collection_kind") == "quest"
            else _validation.opt_int(row.get("quest_id"))
        )
        activity_id = _primary_activity(
            db_conn,
            str(row["collection_id"]),
            quest_id,
            _validation.opt_int(row.get("quest_activity_id")),
            channel=channel,
        )
        row["activity_id"] = activity_id
        if activity_id is not None:
            activity_ids.add(activity_id)
    if sec_suffix is None:
        activity_titles = _fetch_names(
            conn, "activities", "activity_id", activity_ids, loc_suffix, channel=channel
        )
        for row in rows:
            activity_id = _validation.opt_int(row.get("activity_id"))
            row["activity_title"] = (
                activity_titles.get(activity_id) if activity_id is not None else None
            )
        return
    bilingual_titles = _fetch_bilingual_names(
        conn, "activities", "activity_id", activity_ids, loc_suffix, sec_suffix, channel=channel
    )
    for row in rows:
        activity_id = _validation.opt_int(row.get("activity_id"))
        pair = bilingual_titles.get(activity_id) if activity_id is not None else None
        row["activity_title"] = pair[0] if pair is not None else None
        row["secondary_activity_title"] = pair[1] if pair is not None else None


def fetch_dialogue_refs_for_keys(
    conn: sqlite3.Connection,
    db_conn: SqliteConnectionPool,
    text_keys: Sequence[str],
    *,
    channel: Channel | None = None,
    locale: Locale,
    doc_ids_by_key: Mapping[str, int] | None = None,
    resolved_filter: _validation._ResolvedTextFilter,
) -> dict[str, list[m.DialogueLineRef]]:
    if not text_keys:
        return {}
    active_channel = resolved_filter.channel if channel is None else channel
    loc_suffix = _validation.locale_suffix(locale)
    flag_col = _sql.channel_flag_col(active_channel)
    line_clauses, line_params = _sql.dialogue_line_filter_sql(resolved_filter, active_channel)
    extra_sql = (" AND " + " AND ".join(line_clauses)) if line_clauses else ""
    sql = (
        f"SELECT dl.text_key, dl.collection_id, dl.dialog_node_id, dl.speaker_id, "
        f"dl.override_speaker_id, dl.title_speaker_id, dl.talk_role_type_id, dl.talk_role_id, "
        f"dl.doc_id_{loc_suffix} AS doc_id, c.conv_key AS conversation_key, c.subquest_id, "
        f"c.source_kind, c.talk_id, c.talk_type, dc.kind AS collection_kind, "
        f"dc.source_id, dc.quest_family, dc.title_{loc_suffix} AS collection_title, "
        f"q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
        f"ch.title_{loc_suffix} AS chapter_title, "
        "q.activity_id AS quest_activity_id "
        "FROM dialogue_lines dl INDEXED BY idx_dialogue_lines_text_key "
        f"JOIN conversations c ON c.conversation_id = dl.conversation_id AND c.{flag_col} = 1 "
        "JOIN dialogue_collections dc ON dc.channel = ? AND dc.collection_id = dl.collection_id "
        "LEFT JOIN quests q ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
        "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
        f"WHERE dl.text_key IN ({{ph}}) AND dl.{flag_col} = 1 "
        f"AND dl.doc_id_{loc_suffix} IS NOT NULL{extra_sql} "
        f"ORDER BY dl.text_key ASC, {_case_order_sql('dc.kind', COLLECTION_KIND_ORDER)} ASC, "
        f"{_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
        "dc.sort_order ASC, dc.collection_id ASC, c.seq_idx ASC, dl.seq_idx ASC, dl.line_id ASC"
    )
    talk_role_types = db_conn.talk_role_types
    by_key: dict[str, list[dict[str, object]]] = defaultdict(list)
    kept_rows = list[dict[str, object]]()
    for row in _sql.chunked_dicts(
        conn, sql, text_keys, prefix=(active_channel,), suffix=line_params
    ):
        text_key = str(row["text_key"])
        if doc_ids_by_key is not None and _validation.as_int(row["doc_id"]) != doc_ids_by_key.get(
            text_key
        ):
            continue
        rt_id = _validation.opt_int(row["talk_role_type_id"])
        row["talk_role_type"] = talk_role_types.get(rt_id) if rt_id is not None else None
        row["jump_kind"] = _jump_kind(row["collection_kind"])
        by_key[text_key].append(row)
        kept_rows.append(row)
    if not kept_rows:
        return {}
    _fill_speaker_names(conn, kept_rows, loc_suffix)
    _fill_activity_titles(conn, db_conn, kept_rows, loc_suffix, channel=active_channel)
    return {
        text_key: _sql.convert_rows(m.DialogueLineRef, rows) for text_key, rows in by_key.items()
    }


def fetch_subtitle_refs_for_keys(
    conn: sqlite3.Connection,
    db_conn: SqliteConnectionPool,
    subtitle_keys: Sequence[str],
    *,
    channel: Channel | None = None,
    locale: Locale,
    doc_ids_by_key: Mapping[str, int] | None = None,
    resolved_filter: _validation._ResolvedTextFilter,
) -> dict[str, list[m.DialogueLineRef]]:
    if not subtitle_keys:
        return {}
    active_channel = resolved_filter.channel if channel is None else channel
    loc_suffix = _validation.locale_suffix(locale)
    sub_clauses, sub_params = _sql.subtitle_ref_filter_sql(resolved_filter, active_channel)
    extra_sql = (" AND " + " AND ".join(sub_clauses)) if sub_clauses else ""
    sql = (
        f"SELECT qs.subtitle_key AS text_key, qs.quest_id, qs.subquest_id, qs.cutscene_id, "
        f"qs.doc_id_{loc_suffix} AS doc_id, dc.collection_id, dc.kind AS collection_kind, "
        f"dc.source_id, dc.quest_family, dc.title_{loc_suffix} AS collection_title, "
        f"q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
        f"ch.title_{loc_suffix} AS chapter_title, "
        "q.activity_id AS quest_activity_id "
        "FROM quest_subtitles qs INDEXED BY idx_quest_subtitles_key "
        "JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id "
        "JOIN dialogue_collections dc ON dc.channel = q.channel "
        "AND dc.collection_id = q.collection_id "
        "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
        f"WHERE qs.channel = ? AND qs.subtitle_key IN ({{ph}}) "
        f"AND qs.doc_id_{loc_suffix} IS NOT NULL{extra_sql} "
        f"ORDER BY qs.subtitle_key ASC, "
        f"{_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
        "dc.sort_order ASC, qs.seq_idx ASC, qs.cutscene_id ASC"
    )
    by_key: dict[str, list[dict[str, object]]] = defaultdict(list)
    kept_rows = list[dict[str, object]]()
    for row in _sql.chunked_dicts(
        conn, sql, subtitle_keys, prefix=(active_channel,), suffix=sub_params
    ):
        text_key = str(row["text_key"])
        if doc_ids_by_key is not None and _validation.as_int(row["doc_id"]) != doc_ids_by_key.get(
            text_key
        ):
            continue
        row["jump_kind"] = "collection"
        row["source_kind"] = "subtitle"
        by_key[text_key].append(row)
        kept_rows.append(row)
    if not kept_rows:
        return {}
    _fill_activity_titles(conn, db_conn, kept_rows, loc_suffix, channel=active_channel)
    return {
        text_key: _sql.convert_rows(m.DialogueLineRef, rows) for text_key, rows in by_key.items()
    }


class DialogueService:
    def __init__(
        self,
        *,
        db_conn: SqliteConnectionPool,
        autocomplete: AutocompleteService,
        manifest: Manifest,
        has_beta: bool | None = None,
        limits: m.QueryLimits = _validation.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._autocomplete = db_conn, autocomplete
        self._manifest, self._limits = manifest, limits
        self._has_beta = manifest.latest_beta is not None if has_beta is None else has_beta

    def has_dialogue(self, channel: Channel = "REL") -> bool:
        resolved_channel = _validation.validate_channel(channel)
        return self._db_conn.has_dialogue(resolved_channel)

    def _validate_channel(self, channel: Channel) -> Channel:
        return _validation.validate_channel(channel, has_beta=self._has_beta)

    def _speakers_batch(
        self,
        conn: sqlite3.Connection,
        collection_ids: Sequence[str],
        loc_suffix: str,
        *,
        channel: Channel,
    ) -> dict[str, list[m.CollectionSpeakerBreakdown]]:
        if not collection_ids:
            return {}
        raw: dict[str, list[tuple[int, int, int, bool, str, str]]] = defaultdict(list)
        sql = (
            "SELECT collection_id, speaker_id, line_count, voiced_line_count, "
            "is_metadata_fallback, override_variants_json, title_variants_json "
            "FROM collection_speaker_counts "
            "WHERE channel = ? AND collection_id IN ({ph}) "
            "ORDER BY collection_id ASC, line_count DESC, speaker_id ASC"
        )
        for (
            collection_id,
            speaker_id,
            line_count,
            voiced_line_count,
            is_fallback,
            override_json,
            title_json,
        ) in _sql.iter_chunked(conn, sql, collection_ids, prefix=(channel,)):
            raw[str(collection_id)].append(
                (
                    _validation.as_int(speaker_id),
                    _validation.as_int(line_count),
                    _validation.as_int(voiced_line_count),
                    bool(is_fallback),
                    str(override_json),
                    str(title_json),
                )
            )
        return _resolve_breakdowns(conn, raw, loc_suffix, _build_collection_speaker_breakdown)

    def _speakers_merged(
        self,
        conn: sqlite3.Connection,
        collection_ids: Sequence[str],
        loc_suffix: str,
        *,
        channel: Channel,
    ) -> list[m.CollectionSpeakerBreakdown]:
        if not collection_ids:
            return []
        raw_rows: list[tuple[int, int, int, bool, str, str]] = []
        sql = (
            "SELECT speaker_id, line_count, voiced_line_count, is_metadata_fallback, "
            "override_variants_json, title_variants_json "
            "FROM collection_speaker_counts WHERE channel = ? AND collection_id IN ({ph})"
        )
        for (
            speaker_id,
            line_count,
            voiced_line_count,
            is_fallback,
            override_json,
            title_json,
        ) in _sql.iter_chunked(conn, sql, collection_ids, prefix=(channel,)):
            raw_rows.append(
                (
                    _validation.as_int(speaker_id),
                    _validation.as_int(line_count),
                    _validation.as_int(voiced_line_count),
                    bool(is_fallback),
                    str(override_json),
                    str(title_json),
                )
            )
        return _resolve_breakdowns(
            conn, {0: raw_rows}, loc_suffix, _build_collection_speaker_breakdown
        ).get(0, [])

    def _activities_by_ids(
        self,
        conn: sqlite3.Connection,
        activity_ids: Sequence[int],
        loc_suffix: str,
        *,
        channel: Channel,
    ) -> list[m.ActivitySummary]:
        if not activity_ids:
            return []
        sql = (
            f"SELECT a.activity_id, a.name_{loc_suffix} AS title, "
            "(SELECT COUNT(*) FROM activity_links al "
            "WHERE al.channel = a.channel AND al.activity_id = a.activity_id) "
            "AS link_count FROM activities a WHERE a.channel = ? AND a.activity_id IN ({ph}) "
            "ORDER BY a.activity_id ASC"
        )
        return _sql.convert_rows(
            m.ActivitySummary,
            _sql.chunked_dicts(conn, sql, sorted(set(activity_ids)), prefix=(channel,)),
        )

    def browse_counts(self, *, channel: Channel = "REL") -> m.DialogueBrowseCounts:
        resolved_channel = self._validate_channel(channel)
        with self._db_conn.acquire() as conn:
            chapters = _sql.scalar_int(
                conn, "SELECT COUNT(*) FROM chapters WHERE channel = ?", (resolved_channel,)
            )
            by_kind = {
                str(kind): _validation.as_int(count)
                for kind, count in conn.execute(
                    "SELECT kind, COUNT(*) FROM dialogue_collections "
                    "WHERE channel = ? GROUP BY kind",
                    (resolved_channel,),
                )
            }
            non_empty_quests = _sql.scalar_int(
                conn,
                "SELECT COUNT(*) FROM dialogue_collections dc "
                "LEFT JOIN quests q ON q.channel = dc.channel "
                "AND q.collection_id = dc.collection_id "
                "WHERE dc.channel = ? AND dc.kind = 'quest' AND ("
                "dc.line_count > 0 OR dc.redacted_line_count > 0 OR EXISTS ("
                "SELECT 1 FROM quest_subtitles qs "
                "WHERE qs.channel = dc.channel AND qs.quest_id = q.quest_id))",
                (resolved_channel,),
            )
            quest_tags = _sql.scalar_int(
                conn,
                "SELECT COUNT(DISTINCT quest_tag) FROM quests "
                "WHERE channel = ? AND quest_tag IS NOT NULL",
                (resolved_channel,),
            )
            quest_series = _sql.scalar_int(
                conn,
                "SELECT COUNT(*) FROM ("
                "SELECT series FROM quests "
                "WHERE channel = ? AND series IS NOT NULL AND series > 0 "
                "GROUP BY series HAVING COUNT(*) >= 2)",
                (resolved_channel,),
            )
            activities = _sql.scalar_int(
                conn, "SELECT COUNT(*) FROM activities WHERE channel = ?", (resolved_channel,)
            )
        pools = (
            by_kind.get("talk_type", 0)
            + by_kind.get("global_dialog", 0)
            + by_kind.get("reminder", 0)
        )
        return m.DialogueBrowseCounts(
            chapters=chapters,
            quests=by_kind.get("quest", 0),
            non_empty_quests=non_empty_quests,
            quest_series=quest_series,
            quest_tags=quest_tags,
            activities=activities,
            anecdotes=by_kind.get("anecdote", 0),
            pools=pools,
            homeworld=by_kind.get("homeworld", 0),
            gcg=by_kind.get("gcg", 0),
            role_combat=by_kind.get("role_combat", 0),
            npc=by_kind.get("npc", 0),
        )

    def list_quests(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
        query: str | None = None,
        include_empty: bool = True,
        change_filter: DialogueChangeFilter = "all",
        limit: int | None = 50,
        offset: int = 0,
    ) -> m.QuestListPage:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        _validation.validate_bound(offset, None, name="offset")
        _validation.validate_limit(limit, self._limits.max_collection_limit, name="limit")
        clauses: list[str] = ["dc.channel = ?", "dc.kind = 'quest'"]
        params: list[object] = [resolved_channel]
        if quest_family is not None:
            _validation.validate_quest_family(quest_family)
            clauses.append("dc.quest_family = ?")
            params.append(quest_family)
        if quest_tag is not None and quest_tag.strip():
            clauses.append("q.quest_tag = ?")
            params.append(quest_tag.strip())
        if not include_empty:
            clauses.append(
                "(dc.line_count > 0 OR dc.redacted_line_count > 0 OR EXISTS ("
                "SELECT 1 FROM quest_subtitles qs "
                "WHERE qs.channel = dc.channel AND qs.quest_id = q.quest_id))"
            )
        if query is not None and query.strip():
            raw_q = query.strip()
            norm_q = normalize_for_search(raw_q).strip()
            sub_clauses: list[str] = []
            if norm_q:
                like_pat = f"%{_escape_like(norm_q)}%"
                sub_clauses.append(f"dc.title_{loc_suffix}_norm LIKE ? ESCAPE '\\'")
                params.append(like_pat)
                sub_clauses.append(f"ch.title_{loc_suffix}_norm LIKE ? ESCAPE '\\'")
                params.append(like_pat)
                sub_clauses.append(f"ch.num_{loc_suffix}_norm LIKE ? ESCAPE '\\'")
                params.append(like_pat)
            raw_quest_id = raw_q[6:].strip() if raw_q.lower().startswith("quest:") else raw_q
            if is_ascii_int(raw_quest_id):
                quest_id_val = int(raw_quest_id)
                if quest_id_val <= (1 << 63) - 1:
                    sub_clauses.append("q.quest_id = ?")
                    params.append(quest_id_val)
            if sub_clauses:
                clauses.append(f"({' OR '.join(sub_clauses)})")
        base_where_sql = f"WHERE {' AND '.join(clauses)}"
        item_clauses = list(clauses)
        if resolved_change == "changed":
            item_clauses.append("dcc.collection_id IS NOT NULL")
        elif resolved_change == "new":
            item_clauses.append("dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1")
        item_where_sql = f"WHERE {' AND '.join(item_clauses)}"
        count_sql = (
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL "
            "AND dcc.is_new_collection = 1 THEN 1 ELSE 0 END), 0) "
            "FROM dialogue_collections dc "
            "LEFT JOIN quests q ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
            "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
            "LEFT JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = dc.channel AND dcc.collection_id = dc.collection_id "
            f"AND {_active_cl_sql('dcc', loc_suffix)} "
            f"{base_where_sql}"
        )
        items_sql = (
            "WITH ch_min AS ("
            "SELECT q2.chapter_id, dc2.quest_family, MIN(dc2.sort_order) AS min_sort "
            "FROM quests q2 "
            "JOIN dialogue_collections dc2 ON dc2.channel = q2.channel "
            "AND dc2.collection_id = q2.collection_id "
            "WHERE q2.channel = ? AND q2.chapter_id IS NOT NULL "
            "GROUP BY q2.chapter_id, dc2.quest_family"
            ") "
            f"{_collection_summary_from(loc_suffix, include_changelog_status=True)} "
            "LEFT JOIN ch_min ON ch_min.chapter_id = q.chapter_id "
            "AND ch_min.quest_family IS dc.quest_family "
            f"{item_where_sql} "
            f"ORDER BY {_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
            "COALESCE(ch_min.min_sort, dc.sort_order) ASC, "
            "(q.chapter_id IS NULL) ASC, q.chapter_id ASC, q.chapter_seq_idx ASC, "
            "dc.sort_order ASC, dc.collection_id ASC LIMIT ? OFFSET ?"
        )
        with self._db_conn.acquire() as conn:
            cnt_row = conn.execute(count_sql, params).fetchone()
            all_count = _validation.as_int(cnt_row[0]) if cnt_row is not None else 0
            changed_count = _validation.as_int(cnt_row[1]) if cnt_row is not None else 0
            new_count = _validation.as_int(cnt_row[2]) if cnt_row is not None else 0
            filter_counts = m.DialogueChangeFilterCounts(
                all=all_count, changed=changed_count, new=new_count
            )
            total = (
                changed_count
                if resolved_change == "changed"
                else (new_count if resolved_change == "new" else all_count)
            )
            items = (
                []
                if limit == 0
                else _sql.query_structs(
                    conn,
                    m.CollectionSummary,
                    items_sql,
                    [resolved_channel, *params, -1 if limit is None else limit, offset],
                )
            )
        return m.QuestListPage(
            channel=resolved_channel,
            locale=locale,
            total=total,
            limit=limit,
            offset=offset,
            quests=items,
            filter_counts=filter_counts,
        )

    def list_collections_page(
        self,
        kind: CollectionKind,
        *,
        locale: Locale = "CHS",
        channel: Channel = "REL",
        query: str | None = None,
        change: DialogueChangeFilter = "all",
        page: int = 1,
        limit: int = 50,
    ) -> m.CollectionListPage:
        resolved_channel = self._validate_channel(channel)
        _validation.validate_collection_kind(kind)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change)
        if page < 1:
            raise ValueError("page must be >= 1")
        _validation.validate_limit(limit, self._limits.max_collection_limit, name="limit")
        offset = (page - 1) * limit
        clauses: list[str] = ["dc.channel = ?", "dc.kind = ?"]
        params: list[object] = [resolved_channel, kind]
        if query is not None and query.strip():
            raw_q = query.strip()
            lower_q = raw_q.lower()
            norm_q = normalize_for_search(raw_q).strip()
            sub_clauses: list[str] = ["LOWER(dc.collection_id) = ?"]
            params.append(lower_q)
            if norm_q:
                like_pat = f"%{_escape_like(norm_q)}%"
                sub_clauses.append(f"dc.title_{loc_suffix}_norm LIKE ? ESCAPE '\\'")
                params.append(like_pat)
            prefix = f"{kind}:"
            raw_id = raw_q[len(prefix) :].strip() if lower_q.startswith(prefix) else raw_q
            if is_ascii_int(raw_id):
                id_val = int(raw_id)
                if id_val <= _MAX_SQLITE_INT:
                    sub_clauses.append("dc.source_id = ?")
                    params.append(id_val)
            clauses.append(f"({' OR '.join(sub_clauses)})")
        base_where_sql = f"WHERE {' AND '.join(clauses)}"
        item_clauses = list(clauses)
        if resolved_change == "changed":
            item_clauses.append("dcc.collection_id IS NOT NULL")
        elif resolved_change == "new":
            item_clauses.append("dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1")
        item_where_sql = f"WHERE {' AND '.join(item_clauses)}"
        count_sql = (
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL "
            "AND dcc.is_new_collection = 1 THEN 1 ELSE 0 END), 0) "
            "FROM dialogue_collections dc "
            "LEFT JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = dc.channel AND dcc.collection_id = dc.collection_id "
            f"AND {_active_cl_sql('dcc', loc_suffix)} "
            f"{base_where_sql}"
        )
        items_sql = (
            f"{_collection_summary_from(loc_suffix, include_changelog_status=True)} "
            f"{item_where_sql} "
            "ORDER BY dc.sort_order ASC, dc.collection_id ASC LIMIT ? OFFSET ?"
        )
        with self._db_conn.acquire() as conn:
            cnt_row = conn.execute(count_sql, params).fetchone()
            all_count = _validation.as_int(cnt_row[0]) if cnt_row is not None else 0
            changed_count = _validation.as_int(cnt_row[1]) if cnt_row is not None else 0
            new_count = _validation.as_int(cnt_row[2]) if cnt_row is not None else 0
            change_counts = m.DialogueChangeFilterCounts(
                all=all_count, changed=changed_count, new=new_count
            )
            total = (
                changed_count
                if resolved_change == "changed"
                else (new_count if resolved_change == "new" else all_count)
            )
            items = (
                []
                if limit == 0 or offset > _MAX_SQLITE_INT
                else _sql.query_structs(
                    conn,
                    m.CollectionSummary,
                    items_sql,
                    [*params, limit, offset],
                )
            )
        return m.CollectionListPage(
            kind=kind,
            items=items,
            total=total,
            page=page,
            limit=limit,
            change_counts=change_counts,
        )

    def list_collections(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        change_filter: DialogueChangeFilter = "all",
    ) -> list[m.CollectionSummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        clauses, params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        all_clauses = ["dc.channel = ?", *clauses]
        if resolved_change == "changed":
            all_clauses.append("dcc.collection_id IS NOT NULL")
        elif resolved_change == "new":
            all_clauses.append("dcc.collection_id IS NOT NULL AND dcc.is_new_collection = 1")
        all_params: list[object] = [resolved_channel, *params]
        sql = (
            f"{_collection_summary_from(loc_suffix, include_changelog_status=True)} "
            f"WHERE {' AND '.join(all_clauses)} "
            f"ORDER BY {_case_order_sql('dc.kind', COLLECTION_KIND_ORDER)} ASC, "
            f"{_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
            "dc.sort_order ASC, dc.collection_id ASC"
        )
        with self._db_conn.acquire() as conn:
            return _sql.query_structs(conn, m.CollectionSummary, sql, all_params)

    def get_collection_speakers(
        self, collection_id: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> list[m.CollectionSpeakerBreakdown]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        with self._db_conn.acquire() as conn:
            exists = conn.execute(
                "SELECT 1 FROM dialogue_collections WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            if exists is None:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            return self._speakers_batch(
                conn, [collection_id], loc_suffix, channel=resolved_channel
            ).get(collection_id, [])

    def get_collection(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_speakers: bool = True,
    ) -> m.CollectionDetail:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        with self._db_conn.acquire() as conn:
            coll_sql = (
                f"{_collection_summary_from(loc_suffix, include_changelog_status=True)} "
                "WHERE dc.channel = ? AND dc.collection_id = ?"
            )
            collections = _sql.query_structs(
                conn, m.CollectionSummary, coll_sql, (resolved_channel, collection_id)
            )
            if not collections:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            collection = collections[0]
            voiced_line_count = _sql.scalar_int(
                conn,
                "SELECT voiced_line_count FROM dialogue_collections "
                "WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            )
            secondary_title: str | None = None
            secondary_desc: str | None = None
            secondary_chapter_num: str | None = None
            secondary_chapter_title: str | None = None
            if sec_suffix is not None:
                sec_row = conn.execute(
                    f"SELECT dc.title_{sec_suffix}, dc.desc_{sec_suffix}, "
                    f"ch.num_{sec_suffix}, ch.title_{sec_suffix} "
                    "FROM dialogue_collections dc "
                    "LEFT JOIN quests q ON q.channel = dc.channel "
                    "AND q.collection_id = dc.collection_id "
                    "LEFT JOIN chapters ch ON ch.channel = q.channel "
                    "AND ch.chapter_id = q.chapter_id "
                    "WHERE dc.channel = ? AND dc.collection_id = ?",
                    (resolved_channel, collection_id),
                ).fetchone()
                if sec_row is not None:
                    secondary_title = _opt_str(sec_row[0])
                    secondary_desc = _opt_str(sec_row[1])
                    secondary_chapter_num = _opt_str(sec_row[2])
                    secondary_chapter_title = _opt_str(sec_row[3])
            is_bounded = collection.kind in BOUNDED_COLLECTION_KINDS
            series: int | None = None
            series_ref: m.SeriesRef | None = None
            chapter_ref: m.ChapterRef | None = None
            activities: list[m.ActivitySummary] = []
            subtitle_count = collection.subtitle_count

            if collection.kind == "quest" and collection.source_id is not None:
                quest_id = collection.source_id
                q_row = conn.execute(
                    "SELECT chapter_id, chapter_seq_idx, series, activity_id "
                    "FROM quests WHERE channel = ? AND quest_id = ?",
                    (resolved_channel, quest_id),
                ).fetchone()
                if q_row is not None:
                    chapter_id = _validation.opt_int(q_row[0])
                    seq_idx = _validation.as_int(q_row[1])
                    series = _validation.opt_int(q_row[2])
                    direct_act_id = _validation.opt_int(q_row[3])
                    if series is not None and series > 0:
                        _, quest_activities = self._db_conn.primary_activity_maps_by_channel[
                            resolved_channel
                        ]
                        series_entries = _series.load_series_catalog(
                            conn,
                            channel=resolved_channel,
                            loc_suffix=loc_suffix,
                            series_id=series,
                            quest_activities=quest_activities,
                        )
                        if series_entries:
                            entry = series_entries[0]
                            ordered_qids = [q.quest_id for q in entry.quests]
                            if quest_id in ordered_qids:
                                s_idx = ordered_qids.index(quest_id)
                                series_ref = m.SeriesRef(
                                    series_id=series,
                                    title=entry.title,
                                    quest_count=len(ordered_qids),
                                    seq_idx=s_idx,
                                    prev_quest_id=(ordered_qids[s_idx - 1] if s_idx > 0 else None),
                                    next_quest_id=(
                                        ordered_qids[s_idx + 1]
                                        if s_idx + 1 < len(ordered_qids)
                                        else None
                                    ),
                                )
                    if chapter_id is not None:
                        ch_rows = _sql.query_dicts(
                            conn,
                            f"SELECT {_chapter_summary_cols(loc_suffix)} FROM chapters "
                            "WHERE channel = ? AND chapter_id = ?",
                            (resolved_channel, chapter_id),
                        )
                        if ch_rows:
                            ch_row = ch_rows[0]
                            neighbors = {
                                _validation.as_int(r[0]): _validation.as_int(r[1])
                                for r in conn.execute(
                                    "SELECT chapter_seq_idx, quest_id FROM quests "
                                    "WHERE channel = ? AND chapter_id = ? "
                                    "AND chapter_seq_idx IN (?, ?)",
                                    (resolved_channel, chapter_id, seq_idx - 1, seq_idx + 1),
                                )
                            }
                            ch_row["seq_idx"] = seq_idx
                            ch_row["prev_quest_id"] = neighbors.get(seq_idx - 1)
                            ch_row["next_quest_id"] = neighbors.get(seq_idx + 1)
                            chapter_ref = msgspec.convert(ch_row, m.ChapterRef, strict=False)
                    act_ids: set[int] = set()
                    if direct_act_id is not None:
                        act_ids.add(direct_act_id)
                    for row in conn.execute(
                        "SELECT activity_id FROM activity_links "
                        "WHERE channel = ? AND target_kind = 'quest' AND target_id = ?",
                        (resolved_channel, str(quest_id)),
                    ):
                        act_ids.add(_validation.as_int(row[0]))
                    if chapter_id is not None:
                        for row in conn.execute(
                            "SELECT activity_id FROM activity_links "
                            "WHERE channel = ? AND target_kind = 'chapter' AND target_id = ?",
                            (resolved_channel, str(chapter_id)),
                        ):
                            act_ids.add(_validation.as_int(row[0]))
                    activities = self._activities_by_ids(
                        conn, sorted(act_ids), loc_suffix, channel=resolved_channel
                    )
            elif collection.kind == "activity_talk" and collection.source_id is not None:
                activities = self._activities_by_ids(
                    conn, [collection.source_id], loc_suffix, channel=resolved_channel
                )

            other_locale: Locale = "EN" if locale == "CHS" else "CHS"
            other_suffix = _validation.locale_suffix(other_locale)
            cl_row = conn.execute(
                f"SELECT is_new_collection, new_line_count_{loc_suffix}, "
                f"modified_line_count_{loc_suffix}, new_line_count_{other_suffix}, "
                f"modified_line_count_{other_suffix}, redacted_line_count "
                "FROM dialogue_changelog_collections WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            is_new_in_changelog = bool(cl_row[0]) if cl_row is not None else False
            changelog_new = _validation.as_int(cl_row[1]) if cl_row is not None else 0
            changelog_mod = _validation.as_int(cl_row[2]) if cl_row is not None else 0
            counterpart_new = _validation.as_int(cl_row[3]) if cl_row is not None else 0
            counterpart_mod = _validation.as_int(cl_row[4]) if cl_row is not None else 0
            changelog_redacted = _validation.as_int(cl_row[5]) if cl_row is not None else 0
            sec_changelog_new = counterpart_new if sec_locale == other_locale else 0
            sec_changelog_mod = counterpart_mod if sec_locale == other_locale else 0

            other_channel: Channel | None = (
                "BETA"
                if resolved_channel == "REL" and self._has_beta
                else ("REL" if resolved_channel == "BETA" else None)
            )
            other_channel_has_changelog = False
            if other_channel is not None:
                other_row = conn.execute(
                    "SELECT 1 FROM dialogue_changelog_collections "
                    "WHERE channel = ? AND collection_id = ? "
                    "AND is_new_collection = 0 "
                    "AND (new_line_count_chs > 0 OR new_line_count_en > 0 "
                    "OR modified_line_count_chs > 0 OR modified_line_count_en > 0) "
                    "LIMIT 1",
                    (other_channel, collection_id),
                ).fetchone()
                other_channel_has_changelog = other_row is not None

            redacted_voice_cues: list[m.RedactedVoiceCueView] = []
            redacted_talk_count = 0
            redacted_voiced_line_count = 0
            if collection.redacted_line_count > 0:
                redacted_talk_count = _sql.scalar_int(
                    conn,
                    "SELECT COUNT(*) FROM redacted_talks WHERE channel = ? AND collection_id = ?",
                    (resolved_channel, collection_id),
                )
                redacted_voice_cues = _hydrate_redacted_voice_cues(
                    conn, channel=resolved_channel, collection_id=collection_id
                )
                flag_col = _sql.channel_flag_col(resolved_channel)
                redacted_voiced_line_count = _sql.scalar_int(
                    conn,
                    "SELECT COUNT(*) FROM ("
                    "SELECT DISTINCT rl.source_ns, rl.dialog_node_id "
                    "FROM redacted_talks rt "
                    "JOIN redacted_lines rl ON rl.redacted_talk_id = rt.redacted_talk_id "
                    "JOIN dialogue_voice_refs vr ON vr.source_ns = rl.source_ns "
                    f"AND vr.dialog_node_id = rl.dialog_node_id AND vr.{flag_col} = 1 "
                    "WHERE rt.channel = ? AND rt.collection_id = ?)",
                    (resolved_channel, collection_id),
                )

            if include_speakers:
                speakers = self._speakers_batch(
                    conn, [collection_id], loc_suffix, channel=resolved_channel
                ).get(collection_id, [])
                speaker_count = len(speakers)
            else:
                speakers = []
                speaker_count = _sql.scalar_int(
                    conn,
                    f"SELECT COUNT(DISTINCT s.name_{loc_suffix}) "
                    "FROM collection_speaker_counts csc "
                    "JOIN speakers s ON s.speaker_id = csc.speaker_id "
                    "WHERE csc.channel = ? AND csc.collection_id = ? "
                    f"AND s.name_{loc_suffix} != ''",
                    (resolved_channel, collection_id),
                )

        return m.CollectionDetail(
            channel=resolved_channel,
            locale=locale,
            collection=collection,
            is_bounded=is_bounded,
            series=series,
            series_ref=series_ref,
            chapter=chapter_ref,
            activities=activities,
            subtitle_count=subtitle_count,
            speaker_count=speaker_count,
            voiced_line_count=voiced_line_count,
            redacted_talk_count=redacted_talk_count,
            redacted_voiced_line_count=redacted_voiced_line_count,
            changelog_new_line_count=changelog_new,
            changelog_modified_line_count=changelog_mod,
            secondary_changelog_new_line_count=sec_changelog_new,
            secondary_changelog_modified_line_count=sec_changelog_mod,
            counterpart_locale=other_locale,
            counterpart_changelog_new_line_count=counterpart_new,
            counterpart_changelog_modified_line_count=counterpart_mod,
            other_channel_has_changelog=other_channel_has_changelog,
            changelog_redacted_line_count=changelog_redacted,
            is_new_in_changelog=is_new_in_changelog,
            secondary_title=secondary_title,
            secondary_desc=secondary_desc,
            secondary_chapter_num=secondary_chapter_num,
            secondary_chapter_title=secondary_chapter_title,
            speakers=speakers,
            redacted_voice_cues=redacted_voice_cues,
        )

    def get_collection_content(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_changes: bool = False,
    ) -> m.BoundedCollectionContent:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        flag_col = _sql.channel_flag_col(resolved_channel)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        with self._db_conn.acquire() as conn:
            row = conn.execute(
                "SELECT kind, source_id, redacted_line_count FROM dialogue_collections "
                "WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            kind = str(row[0])
            source_id = _validation.opt_int(row[1])
            redacted_line_count = _validation.as_int(row[2])
            if kind not in BOUNDED_COLLECTION_KINDS:
                raise ValueError(
                    "get_collection_content is only supported for bounded collections; "
                    f"use get_pool_page or get_pool_window for {collection_id!r}"
                )
            conv_sql = (
                f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "
                f"WHERE collection_id = ? AND {flag_col} = 1 "
                "ORDER BY seq_idx ASC, conversation_id ASC"
            )
            conv_rows = _sql.query_dicts(conn, conv_sql, (collection_id,))
            all_convs = _hydrate_conversations(
                conn,
                conv_rows,
                loc_suffix,
                self._db_conn.talk_role_types,
                channel=resolved_channel,
                sec_suffix=sec_suffix,
                include_changes=include_changes,
                locale=locale,
                sec_locale=sec_locale,
            )
            redacted_voice_cues = (
                _hydrate_redacted_voice_cues(
                    conn, channel=resolved_channel, collection_id=collection_id
                )
                if redacted_line_count > 0
                else []
            )
            redacted_talks = (
                _hydrate_redacted_talks(
                    conn,
                    channel=resolved_channel,
                    collection_id=collection_id,
                    loc_suffix=loc_suffix,
                    sec_suffix=sec_suffix,
                )
                if redacted_line_count > 0
                else []
            )
            if kind != "quest" or source_id is None:
                return m.FlatCollectionContent(
                    channel=resolved_channel,
                    locale=locale,
                    secondary_locale=sec_locale,
                    collection_id=collection_id,
                    kind=msgspec.convert(kind, CollectionKind),
                    conversations=all_convs,
                    redacted_talks=redacted_talks,
                    redacted_voice_cues=redacted_voice_cues,
                )
            sec_subquest_cols = (
                f", desc_{sec_suffix} AS secondary_desc, "
                f"step_desc_{sec_suffix} AS secondary_step_desc"
                if sec_suffix is not None
                else ""
            )
            subquest_rows = _sql.query_dicts(
                conn,
                f"SELECT subquest_id, quest_id, sub_order, desc_{loc_suffix} AS desc, "
                f"step_desc_{loc_suffix} AS step_desc{sec_subquest_cols} FROM subquests "
                "WHERE channel = ? AND quest_id = ? ORDER BY sub_order ASC, subquest_id ASC",
                (resolved_channel, source_id),
            )
            subtitles = _hydrate_quest_subtitles(
                conn,
                source_id,
                loc_suffix,
                channel=resolved_channel,
                sec_suffix=sec_suffix,
                include_changes=include_changes,
                locale=locale,
                sec_locale=sec_locale,
            )

        subquest_ids = {_validation.as_int(sub["subquest_id"]) for sub in subquest_rows}
        convs_by_sub, unattached_convs = _partition_items(
            all_convs, lambda conv: conv.subquest_id, subquest_ids
        )
        subs_by_sub, unattached_subs = _partition_items(
            subtitles, lambda sub_item: sub_item.subquest_id, subquest_ids
        )
        redacted_by_sub, unattached_redacted = _partition_items(
            redacted_talks, lambda talk: talk.subquest_id, subquest_ids
        )
        for sub_row in subquest_rows:
            sid = _validation.as_int(sub_row["subquest_id"])
            sub_row["conversations"] = convs_by_sub.get(sid, [])
            sub_row["subtitles"] = subs_by_sub.get(sid, [])
            sub_row["redacted_talks"] = redacted_by_sub.get(sid, [])
            if sec_suffix is not None:
                sub_row["secondary"] = m.SubquestSecondary(
                    desc=str(sub_row["secondary_desc"]),
                    step_desc=str(sub_row["secondary_step_desc"]),
                )
        return m.QuestCollectionContent(
            channel=resolved_channel,
            locale=locale,
            secondary_locale=sec_locale,
            collection_id=collection_id,
            quest_id=source_id,
            subquests=_sql.convert_rows(m.SubquestView, subquest_rows),
            unattached_conversations=unattached_convs,
            unattached_subtitles=unattached_subs,
            unattached_redacted_talks=unattached_redacted,
            redacted_voice_cues=redacted_voice_cues,
        )

    def get_pool_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 50,
        offset: int = 0,
        secondary_locale: Locale | None = None,
        changes_only: bool = False,
    ) -> m.PoolPageResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        flag_col = _sql.channel_flag_col(resolved_channel)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        _validation.validate_bound(offset, None, name="offset")
        _validation.validate_limit(limit, self._limits.max_collection_limit, name="limit")
        with self._db_conn.acquire() as conn:
            row = conn.execute(
                "SELECT kind, conversation_count, redacted_line_count FROM dialogue_collections "
                "WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            if str(row[0]) in BOUNDED_COLLECTION_KINDS:
                raise ValueError(
                    "get_pool_page is only supported for unbounded pool collections: "
                    f"{collection_id!r}"
                )
            redacted_line_count = _validation.as_int(row[2])
            if changes_only:
                change_pred = (
                    f"(dcl.change_kind_{loc_suffix} IS NOT NULL "
                    f"OR dcl.change_kind_{sec_suffix} IS NOT NULL)"
                    if sec_suffix is not None
                    else f"dcl.change_kind_{loc_suffix} IS NOT NULL"
                )
                total_convs = _sql.scalar_int(
                    conn,
                    "SELECT COUNT(DISTINCT dl.conversation_id) "
                    "FROM dialogue_changelog_lines dcl "
                    "JOIN dialogue_lines dl ON dl.line_id = dcl.line_id "
                    f"WHERE dcl.channel = ? AND dl.collection_id = ? AND dl.{flag_col} = 1 "
                    f"AND {change_pred}",
                    (resolved_channel, collection_id),
                )
                if limit == 0 or total_convs == 0:
                    convs: list[m.ConversationView] = []
                else:
                    conv_sql = (
                        f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "
                        "WHERE conversation_id IN ("
                        "SELECT DISTINCT dl.conversation_id "
                        "FROM dialogue_changelog_lines dcl "
                        "JOIN dialogue_lines dl ON dl.line_id = dcl.line_id "
                        f"WHERE dcl.channel = ? AND dl.collection_id = ? AND dl.{flag_col} = 1 "
                        f"AND {change_pred}"
                        f") AND {flag_col} = 1 "
                        "ORDER BY seq_idx ASC, conversation_id ASC LIMIT ? OFFSET ?"
                    )
                    conv_rows = _sql.query_dicts(
                        conn,
                        conv_sql,
                        (
                            resolved_channel,
                            collection_id,
                            -1 if limit is None else limit,
                            offset,
                        ),
                    )
                    convs = _hydrate_conversations(
                        conn,
                        conv_rows,
                        loc_suffix,
                        self._db_conn.talk_role_types,
                        channel=resolved_channel,
                        sec_suffix=sec_suffix,
                        include_changes=True,
                        locale=locale,
                        sec_locale=sec_locale,
                    )
            else:
                total_convs = _validation.as_int(row[1])
                if limit == 0:
                    convs = []
                else:
                    conv_sql = (
                        f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "
                        f"WHERE collection_id = ? AND {flag_col} = 1 "
                        "ORDER BY seq_idx ASC, conversation_id ASC LIMIT ? OFFSET ?"
                    )
                    conv_rows = _sql.query_dicts(
                        conn, conv_sql, (collection_id, -1 if limit is None else limit, offset)
                    )
                    convs = _hydrate_conversations(
                        conn,
                        conv_rows,
                        loc_suffix,
                        self._db_conn.talk_role_types,
                        channel=resolved_channel,
                        sec_suffix=sec_suffix,
                        locale=locale,
                        sec_locale=sec_locale,
                    )
            redacted_voice_cues = (
                _hydrate_redacted_voice_cues(
                    conn, channel=resolved_channel, collection_id=collection_id
                )
                if redacted_line_count > 0
                else []
            )
        return m.PoolPageResponse(
            channel=resolved_channel,
            locale=locale,
            secondary_locale=sec_locale,
            collection_id=collection_id,
            total_conversations=total_convs,
            limit=limit,
            offset=offset,
            changes_only=changes_only,
            conversations=convs,
            redacted_talks=[],
            redacted_voice_cues=redacted_voice_cues,
        )

    def get_redacted_talks_page(
        self,
        collection_id: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 50,
        offset: int = 0,
        secondary_locale: Locale | None = None,
    ) -> m.RedactedTalksPageResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        _validation.validate_bound(offset, None, name="offset")
        _validation.validate_limit(limit, self._limits.max_collection_limit, name="limit")
        with self._db_conn.acquire() as conn:
            row = conn.execute(
                "SELECT redacted_line_count FROM dialogue_collections "
                "WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            redacted_line_count = _validation.as_int(row[0])
            if redacted_line_count == 0:
                total_talks = 0
                talks: list[m.RedactedTalkView] = []
            else:
                total_talks = _sql.scalar_int(
                    conn,
                    "SELECT COUNT(*) FROM redacted_talks WHERE channel = ? AND collection_id = ?",
                    (resolved_channel, collection_id),
                )
                talks = (
                    []
                    if limit == 0 or total_talks == 0
                    else _hydrate_redacted_talks(
                        conn,
                        channel=resolved_channel,
                        collection_id=collection_id,
                        loc_suffix=loc_suffix,
                        sec_suffix=sec_suffix,
                        limit=limit,
                        offset=offset,
                    )
                )
        return m.RedactedTalksPageResponse(
            channel=resolved_channel,
            locale=locale,
            secondary_locale=sec_locale,
            collection_id=collection_id,
            total_talks=total_talks,
            limit=limit,
            offset=offset,
            talks=talks,
        )

    def get_pool_window(
        self,
        collection_id: str,
        dialog_node_id: int,
        *,
        channel: Channel = "REL",
        radius: int = 25,
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
        include_changes: bool = False,
    ) -> m.PoolWindowResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        flag_col = _sql.channel_flag_col(resolved_channel)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        _validation.validate_bound(radius, self._limits.max_pool_radius, name="radius")
        with self._db_conn.acquire() as conn:
            coll_row = conn.execute(
                "SELECT kind, conversation_count FROM dialogue_collections "
                "WHERE channel = ? AND collection_id = ?",
                (resolved_channel, collection_id),
            ).fetchone()
            if coll_row is None:
                raise KeyError(f"Dialogue collection not found: {collection_id!r}")
            if str(coll_row[0]) in BOUNDED_COLLECTION_KINDS:
                raise ValueError(
                    "get_pool_window is only supported for unbounded pool collections: "
                    f"{collection_id!r}"
                )
            total_convs = _validation.as_int(coll_row[1])
            target = conn.execute(
                "SELECT dl.dialog_node_id, c.conv_key, c.seq_idx "
                "FROM dialogue_lines dl INDEXED BY idx_dialogue_lines_pool_node "
                f"JOIN conversations c ON c.conversation_id = dl.conversation_id "
                f"AND c.{flag_col} = 1 "
                f"WHERE dl.collection_id = ? AND dl.dialog_node_id = ? AND dl.{flag_col} = 1 "
                f"AND {unbounded_pool_collection_sql('dl.collection_id')} "
                "ORDER BY dl.line_id ASC LIMIT 1",
                (collection_id, dialog_node_id),
            ).fetchone()
            if target is None:
                raise KeyError(
                    f"Dialog node {dialog_node_id} not found in collection {collection_id!r}"
                )
            target_node_id = _validation.as_int(target[0])
            target_conv_key = str(target[1])
            center_seq_idx = _validation.as_int(target[2])
            window_sql = (
                f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "
                f"WHERE collection_id = ? AND {flag_col} = 1 AND seq_idx >= ? AND seq_idx <= ? "
                "ORDER BY seq_idx ASC, conversation_id ASC"
            )
            conv_rows = _sql.query_dicts(
                conn,
                window_sql,
                (collection_id, center_seq_idx - radius, center_seq_idx + radius),
            )
            convs = _hydrate_conversations(
                conn,
                conv_rows,
                loc_suffix,
                self._db_conn.talk_role_types,
                channel=resolved_channel,
                sec_suffix=sec_suffix,
                include_changes=include_changes,
                locale=locale,
                sec_locale=sec_locale,
            )
        return m.PoolWindowResponse(
            channel=resolved_channel,
            collection_id=collection_id,
            locale=locale,
            secondary_locale=sec_locale,
            target_dialog_node_id=target_node_id,
            target_conversation_key=target_conv_key,
            radius=radius,
            start_seq_idx=convs[0].seq_idx if convs else center_seq_idx,
            end_seq_idx=convs[-1].seq_idx if convs else center_seq_idx,
            total_conversations=total_convs,
            conversations=convs,
        )

    def get_conversation(
        self,
        conversation_key: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: Locale | None = None,
    ) -> m.ConversationResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        flag_col = _sql.channel_flag_col(resolved_channel)
        sec_locale = _validation.validate_secondary_locale(secondary_locale, locale)
        sec_suffix = _validation.locale_suffix(sec_locale) if sec_locale is not None else None
        sec_cols = (
            f", dc.title_{sec_suffix} AS secondary_collection_title, "
            f"ch.num_{sec_suffix} AS secondary_chapter_num, "
            f"ch.title_{sec_suffix} AS secondary_chapter_title, "
            f"CASE WHEN c.subquest_id IS NOT NULL THEN COALESCE(sq.desc_{sec_suffix}, '') END "
            "AS secondary_subquest_desc, "
            "CASE WHEN c.subquest_id IS NOT NULL "
            f"THEN COALESCE(sq.step_desc_{sec_suffix}, '') END "
            "AS secondary_subquest_step_desc"
            if sec_suffix is not None
            else ""
        )
        sql = (
            f"SELECT c.conversation_id, c.conv_key AS conversation_key, c.collection_id, "
            f"c.subquest_id, c.source_kind, c.talk_id, c.talk_type, c.seq_idx, c.line_count, "
            f"c.origin_kind, c.origin_label_chs, c.origin_label_en, c.has_dialog_chains, "
            f"c.conds_json, "
            f"dc.kind AS collection_kind, dc.source_id, dc.quest_family, "
            f"dc.title_{loc_suffix} AS collection_title, "
            f"q.quest_id, q.chapter_id, q.activity_id AS quest_activity_id, "
            f"ch.num_{loc_suffix} AS chapter_num, ch.title_{loc_suffix} AS chapter_title, "
            f"CASE WHEN c.subquest_id IS NOT NULL THEN COALESCE(sq.desc_{loc_suffix}, '') END "
            "AS subquest_desc, "
            f"CASE WHEN c.subquest_id IS NOT NULL THEN COALESCE(sq.step_desc_{loc_suffix}, '') END "
            f"AS subquest_step_desc{sec_cols} FROM conversations c "
            "JOIN dialogue_collections dc ON dc.channel = ? "
            "AND dc.collection_id = c.collection_id "
            "LEFT JOIN quests q ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
            "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
            "LEFT JOIN subquests sq ON sq.channel = dc.channel AND sq.subquest_id = c.subquest_id "
            f"WHERE c.conv_key = ? AND c.{flag_col} = 1"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, (resolved_channel, conversation_key))
            if not rows:
                raise KeyError(f"Conversation not found: {conversation_key!r}")
            row = rows[0]
            _fill_activity_titles(
                conn,
                self._db_conn,
                [row],
                loc_suffix,
                channel=resolved_channel,
                sec_suffix=sec_suffix,
            )
            row["conversation"] = _hydrate_conversations(
                conn,
                [row],
                loc_suffix,
                self._db_conn.talk_role_types,
                channel=resolved_channel,
                sec_suffix=sec_suffix,
                locale=locale,
                sec_locale=sec_locale,
            )[0]
            row["channel"] = resolved_channel
            row["locale"] = locale
            row["secondary_locale"] = sec_locale
            if sec_suffix is not None:
                row["secondary"] = m.ConversationContextSecondary(
                    collection_title=str(row["secondary_collection_title"]),
                    subquest_desc=_opt_str(row["secondary_subquest_desc"]),
                    subquest_step_desc=_opt_str(row["secondary_subquest_step_desc"]),
                    chapter_num=_opt_str(row["secondary_chapter_num"]),
                    chapter_title=_opt_str(row["secondary_chapter_title"]),
                    activity_title=_opt_str(row["secondary_activity_title"]),
                )
        return msgspec.convert(row, m.ConversationResponse, strict=False)

    def list_chapters(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: QuestFamily | None = None,
        chapter_style: str | None = None,
        change_filter: DialogueChangeFilter = "all",
    ) -> list[m.ChapterSummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        clauses: list[str] = ["c.channel = ?"]
        params: list[object] = [resolved_channel, resolved_channel]
        if quest_family is not None:
            _validation.validate_quest_family(quest_family)
            clauses.append("c.quest_family = ?")
            params.append(quest_family)
        if chapter_style is not None:
            clauses.append("c.chapter_style = ?")
            params.append(chapter_style)
        if resolved_change == "changed":
            clauses.append("COALESCE(ch_cl.changed_q, 0) > 0")
        elif resolved_change == "new":
            clauses.append(
                "COALESCE(ch_cl.changed_q, 0) > 0 AND "
                "(c.is_new = 1 OR (c.quest_count > 0 AND COALESCE(ch_cl.new_q, 0) = c.quest_count))"
            )
        sql = (
            "WITH ch_cl AS ("
            "SELECT q.chapter_id, COUNT(*) AS changed_q, "
            "SUM(CASE WHEN dcc.is_new_collection = 1 THEN 1 ELSE 0 END) AS new_q "
            "FROM quests q "
            "JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = q.channel AND dcc.collection_id = q.collection_id "
            f"WHERE q.channel = ? AND q.chapter_id IS NOT NULL "
            f"AND {_active_cl_sql('dcc', loc_suffix)} "
            "GROUP BY q.chapter_id"
            ") "
            f"SELECT {_chapter_summary_cols(loc_suffix, 'c.')}, c.num_chs AS _num_chs, "
            "CASE WHEN COALESCE(ch_cl.changed_q, 0) = 0 THEN NULL "
            "WHEN c.is_new = 1 OR (c.quest_count > 0 AND COALESCE(ch_cl.new_q, 0) = c.quest_count) "
            "THEN 'new' ELSE 'changed' END AS changelog_status "
            "FROM chapters c "
            "LEFT JOIN ch_cl ON ch_cl.chapter_id = c.chapter_id "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY {_case_order_sql('c.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
            "c.chapter_id ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, params)
            ordered = _series.order_chapter_rows(rows)
            _enrich_chapter_rows(conn, ordered, loc_suffix, channel=resolved_channel)
        return _sql.convert_rows(m.ChapterSummary, ordered)

    def get_chapter(
        self, chapter_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ChapterResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        with self._db_conn.acquire() as conn:
            ch_rows = _sql.query_dicts(
                conn,
                f"SELECT {_chapter_summary_cols(loc_suffix)} FROM chapters "
                "WHERE channel = ? AND chapter_id = ?",
                (resolved_channel, chapter_id),
            )
            if not ch_rows:
                raise KeyError(f"Chapter not found: {chapter_id}")
            _enrich_chapter_rows(conn, ch_rows, loc_suffix, channel=resolved_channel)
            chapter = msgspec.convert(ch_rows[0], m.ChapterSummary, strict=False)
            quest_sql = (
                f"SELECT q.quest_id, q.collection_id, q.chapter_seq_idx AS seq_idx, "
                f"dc.quest_family, dc.title_{loc_suffix} AS title, dc.desc_{loc_suffix} AS desc, "
                "q.quest_tag, q.series, "
                "CASE WHEN q.series IS NOT NULL AND q.series > 0 THEN "
                "(SELECT COUNT(*) FROM quests q_sc "
                "WHERE q_sc.channel = q.channel AND q_sc.series = q.series) "
                "ELSE 0 END AS series_quest_count, "
                "q.activity_id, dc.line_count, dc.conversation_count, "
                "dc.redacted_line_count, "
                "(SELECT COUNT(*) FROM quest_subtitles qs "
                "WHERE qs.channel = q.channel AND qs.quest_id = q.quest_id) "
                "AS subtitle_count FROM quests q "
                "JOIN dialogue_collections dc ON dc.channel = q.channel "
                "AND dc.collection_id = q.collection_id "
                "WHERE q.channel = ? AND q.chapter_id = ? "
                "ORDER BY q.chapter_seq_idx ASC, q.quest_id ASC"
            )
            quest_rows = _sql.query_dicts(conn, quest_sql, (resolved_channel, chapter_id))
            _, quest_activities = self._db_conn.primary_activity_maps_by_channel[resolved_channel]
            act_ids: set[int] = {
                _validation.as_int(r[0])
                for r in conn.execute(
                    "SELECT activity_id FROM activity_links "
                    "WHERE channel = ? AND target_kind = 'chapter' AND target_id = ?",
                    (resolved_channel, str(chapter_id)),
                )
            }
            for q_row in quest_rows:
                qid = _validation.as_int(q_row["quest_id"])
                act_id = _validation.opt_int(q_row["activity_id"])
                if act_id is None and qid in quest_activities:
                    act_id = quest_activities[qid][0]
                q_row["activity_id"] = act_id
                if act_id is not None:
                    act_ids.add(act_id)
                for linked_act in quest_activities.get(qid, ()):
                    act_ids.add(linked_act)
            activities = self._activities_by_ids(
                conn, sorted(act_ids), loc_suffix, channel=resolved_channel
            )
            act_titles = {act.activity_id: act.title for act in activities}
            collection_ids = [str(q_row["collection_id"]) for q_row in quest_rows]
            redacted_cids = [
                str(q_row["collection_id"])
                for q_row in quest_rows
                if _validation.as_int(q_row["redacted_line_count"]) > 0
            ]
            voiced_by_coll = _redacted_voiced_counts_by_collection(
                conn, redacted_cids, channel=resolved_channel
            )
            cues_by_coll = _hydrate_redacted_voice_cues_batch(
                conn, redacted_cids, channel=resolved_channel
            )
            for q_row in quest_rows:
                cid = str(q_row["collection_id"])
                act_id = _validation.opt_int(q_row["activity_id"])
                q_row["activity_title"] = act_titles.get(act_id) if act_id is not None else None
                q_row["redacted_voiced_line_count"] = voiced_by_coll.get(cid, 0)
                q_row["redacted_voice_cues"] = cues_by_coll.get(cid, [])
            speakers = self._speakers_merged(
                conn, collection_ids, loc_suffix, channel=resolved_channel
            )
            chapter_redacted_cues = _aggregate_redacted_voice_cues(cues_by_coll, collection_ids)
            sibling_chapters, sibling_relation, sibling_group_id = _build_sibling_chapters(
                conn,
                chapter,
                chapter.series_ids,
                loc_suffix,
                channel=resolved_channel,
            )
        return m.ChapterResponse(
            channel=resolved_channel,
            locale=locale,
            chapter=chapter,
            quests=_sql.convert_rows(m.ChapterQuestSummary, quest_rows),
            speakers=speakers,
            activities=activities,
            redacted_voiced_line_count=chapter.redacted_voiced_line_count,
            redacted_voice_cues=chapter_redacted_cues,
            sibling_chapters=sibling_chapters,
            sibling_relation=sibling_relation,
            sibling_group_id=sibling_group_id,
            series_ids=chapter.series_ids,
        )

    def list_quest_series(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: QuestFamily | None = None,
        change_filter: DialogueChangeFilter = "all",
    ) -> list[m.QuestSeriesSummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        if quest_family is not None:
            _validation.validate_quest_family(quest_family)
        with self._db_conn.acquire() as conn:
            _, quest_activities = self._db_conn.primary_activity_maps_by_channel[resolved_channel]
            catalog = _series.load_series_catalog(
                conn,
                channel=resolved_channel,
                loc_suffix=loc_suffix,
                include_changelog=True,
                quest_activities=quest_activities,
            )
            filtered: list[_series.SeriesCatalogEntry] = []
            for entry in catalog:
                if quest_family is not None and quest_family not in entry.quest_families:
                    continue
                if resolved_change == "changed" and entry.changelog_status is None:
                    continue
                if resolved_change == "new" and entry.changelog_status != "new":
                    continue
                filtered.append(entry)
            redacted_cids = [
                q.collection_id
                for entry in filtered
                if entry.redacted_line_count > 0
                for q in entry.quests
                if q.redacted_line_count > 0
            ]
            voiced_by_coll = _redacted_voiced_counts_by_collection(
                conn, redacted_cids, channel=resolved_channel
            )
        return [
            m.QuestSeriesSummary(
                series_id=entry.series_id,
                title=entry.title,
                quest_families=entry.quest_families,
                quest_count=len(entry.quests),
                chapter_count=len(entry.chapter_ids),
                line_count=entry.line_count,
                conversation_count=entry.conversation_count,
                redacted_line_count=entry.redacted_line_count,
                redacted_voiced_line_count=sum(
                    voiced_by_coll.get(q.collection_id, 0) for q in entry.quests
                ),
                quest_titles=entry.quest_titles,
                changelog_status=entry.changelog_status,
            )
            for entry in filtered
        ]

    def get_quest_series(
        self, series_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.QuestSeriesResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        with self._db_conn.acquire() as conn:
            _, quest_activities = self._db_conn.primary_activity_maps_by_channel[resolved_channel]
            catalog = _series.load_series_catalog(
                conn,
                channel=resolved_channel,
                loc_suffix=loc_suffix,
                series_id=series_id,
                include_changelog=True,
                include_subtitles=True,
                quest_activities=quest_activities,
            )
            if not catalog:
                raise KeyError(f"Quest series not found: {series_id}")
            entry = catalog[0]
            collection_ids = [q.collection_id for q in entry.quests]
            redacted_cids = [q.collection_id for q in entry.quests if q.redacted_line_count > 0]
            voiced_by_coll = _redacted_voiced_counts_by_collection(
                conn, redacted_cids, channel=resolved_channel
            )
            cues_by_coll = _hydrate_redacted_voice_cues_batch(
                conn, redacted_cids, channel=resolved_channel
            )
            activities = self._activities_by_ids(
                conn, entry.activity_ids, loc_suffix, channel=resolved_channel
            )
            act_titles = {act.activity_id: act.title for act in activities}
            speakers = self._speakers_merged(
                conn, collection_ids, loc_suffix, channel=resolved_channel
            )
        series_redacted_cues = _aggregate_redacted_voice_cues(cues_by_coll, collection_ids)
        total_redacted_voiced = sum(voiced_by_coll.get(q.collection_id, 0) for q in entry.quests)
        quests: list[m.QuestSeriesQuest] = []
        for idx, q in enumerate(entry.quests):
            act_id = q.activity_id
            if act_id is None and (linked := quest_activities.get(q.quest_id)):
                act_id = linked[0]
            quests.append(
                m.QuestSeriesQuest(
                    quest_id=q.quest_id,
                    collection_id=q.collection_id,
                    seq_idx=idx,
                    quest_family=q.quest_family,
                    title=q.title,
                    desc=q.desc,
                    chapter_id=q.chapter_id,
                    chapter_num=q.chapter_num,
                    chapter_title=q.chapter_title,
                    quest_tag=q.quest_tag,
                    activity_id=act_id,
                    activity_title=act_titles.get(act_id) if act_id is not None else None,
                    line_count=q.line_count,
                    conversation_count=q.conversation_count,
                    subtitle_count=q.subtitle_count,
                    redacted_line_count=q.redacted_line_count,
                    redacted_voiced_line_count=voiced_by_coll.get(q.collection_id, 0),
                    redacted_voice_cues=cues_by_coll.get(q.collection_id, []),
                )
            )
        summary = m.QuestSeriesSummary(
            series_id=entry.series_id,
            title=entry.title,
            quest_families=entry.quest_families,
            quest_count=len(entry.quests),
            chapter_count=len(entry.chapter_ids),
            line_count=entry.line_count,
            conversation_count=entry.conversation_count,
            redacted_line_count=entry.redacted_line_count,
            redacted_voiced_line_count=total_redacted_voiced,
            quest_titles=entry.quest_titles,
            changelog_status=entry.changelog_status,
        )
        return m.QuestSeriesResponse(
            channel=resolved_channel,
            locale=locale,
            series=summary,
            quests=quests,
            speakers=speakers,
            redacted_voice_cues=series_redacted_cues,
            activities=activities,
        )

    def list_activities(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_filter: DialogueChangeFilter = "all",
    ) -> list[m.ActivitySummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        clauses = ["a.channel = ?"]
        if resolved_change == "changed":
            clauses.append("ac.activity_id IS NOT NULL")
        elif resolved_change == "new":
            clauses.append("ac.activity_id IS NOT NULL AND a.is_new = 1")
        active_cl = _active_cl_sql("dcc", loc_suffix)
        sql = (
            "WITH act_changed AS ("
            "SELECT DISTINCT al.activity_id "
            "FROM activity_links al "
            "JOIN dialogue_changelog_collections dcc ON dcc.channel = al.channel AND ("
            "(al.target_kind = 'activity_talk' AND dcc.collection_id = al.target_id) "
            "OR (al.target_kind = 'quest' AND dcc.collection_id = ('quest:' || al.target_id))) "
            f"WHERE al.channel = ? AND {active_cl} "
            "UNION "
            "SELECT DISTINCT al.activity_id "
            "FROM activity_links al "
            "JOIN quests q ON q.channel = al.channel AND CAST(q.chapter_id AS TEXT) = al.target_id "
            "JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = q.channel AND dcc.collection_id = q.collection_id "
            f"WHERE al.channel = ? AND al.target_kind = 'chapter' AND {active_cl}"
            ") "
            f"SELECT a.activity_id, a.name_{loc_suffix} AS title, "
            "COUNT(al.target_id) AS link_count, "
            "CASE WHEN ac.activity_id IS NULL THEN NULL "
            "WHEN a.is_new = 1 THEN 'new' ELSE 'changed' END AS changelog_status "
            "FROM activities a "
            "LEFT JOIN activity_links al ON al.channel = a.channel "
            "AND al.activity_id = a.activity_id "
            "LEFT JOIN act_changed ac ON ac.activity_id = a.activity_id "
            f"WHERE {' AND '.join(clauses)} "
            f"GROUP BY a.activity_id, a.name_{loc_suffix}, a.is_new, ac.activity_id "
            "ORDER BY a.activity_id ASC"
        )
        with self._db_conn.acquire() as conn:
            return _sql.query_structs(
                conn,
                m.ActivitySummary,
                sql,
                (resolved_channel, resolved_channel, resolved_channel),
            )

    def get_activity(
        self, activity_id: int, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.ActivityResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        with self._db_conn.acquire() as conn:
            row = conn.execute(
                f"SELECT activity_id, name_{loc_suffix} FROM activities "
                "WHERE channel = ? AND activity_id = ?",
                (resolved_channel, activity_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Activity not found: {activity_id}")
            chapter_rows = _sql.query_dicts(
                conn,
                f"SELECT {_chapter_summary_cols(loc_suffix, 'ch.')}, ch.num_chs AS _num_chs "
                "FROM activity_links al "
                "JOIN chapters ch ON ch.channel = al.channel "
                "AND CAST(ch.chapter_id AS TEXT) = al.target_id "
                "WHERE al.channel = ? AND al.activity_id = ? AND al.target_kind = 'chapter' "
                f"ORDER BY {_case_order_sql('ch.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
                "ch.chapter_id ASC",
                (resolved_channel, activity_id),
            )
            ordered_chapter_rows = _series.order_chapter_rows(chapter_rows)
            _enrich_chapter_rows(conn, ordered_chapter_rows, loc_suffix, channel=resolved_channel)
            chapters = _sql.convert_rows(m.ChapterSummary, ordered_chapter_rows)
            quests = _sql.query_structs(
                conn,
                m.CollectionSummary,
                f"{_collection_summary_from(loc_suffix)} "
                "JOIN activity_links al ON al.channel = dc.channel "
                "AND al.target_kind = 'quest' AND al.target_id = CAST(q.quest_id AS TEXT) "
                "WHERE dc.channel = ? AND al.activity_id = ? "
                f"ORDER BY {_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC, "
                "dc.sort_order ASC, dc.collection_id ASC",
                (resolved_channel, activity_id),
            )
            direct_rows = _sql.query_structs(
                conn,
                m.CollectionSummary,
                f"{_collection_summary_from(loc_suffix)} "
                "WHERE dc.channel = ? AND dc.collection_id = ?",
                (resolved_channel, f"activity_talk:{activity_id}"),
            )
        return m.ActivityResponse(
            channel=resolved_channel,
            activity_id=_validation.as_int(row[0]),
            locale=locale,
            title=str(row[1]),
            chapters=chapters,
            quests=quests,
            direct_talks=direct_rows[0] if direct_rows else None,
        )

    def list_quest_tags(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        change_filter: DialogueChangeFilter = "all",
    ) -> list[m.QuestTagSummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        resolved_change = _validation.validate_dialogue_change_filter(change_filter)
        sql = (
            "SELECT q.quest_tag AS tag, COUNT(*) AS quest_count, "
            "COALESCE(SUM(dc.line_count), 0) AS line_count, "
            "GROUP_CONCAT(DISTINCT dc.quest_family) AS families_raw, "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL THEN 1 ELSE 0 END), 0) "
            "AS changed_quest_count, "
            "COALESCE(SUM(CASE WHEN dcc.collection_id IS NOT NULL "
            "AND dcc.is_new_collection = 1 THEN 1 ELSE 0 END), 0) AS new_quest_count "
            "FROM quests q "
            "JOIN dialogue_collections dc ON dc.channel = q.channel "
            "AND dc.collection_id = q.collection_id "
            "LEFT JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = q.channel AND dcc.collection_id = q.collection_id "
            f"AND {_active_cl_sql('dcc', loc_suffix)} "
            "WHERE q.channel = ? AND q.quest_tag IS NOT NULL "
            "GROUP BY q.quest_tag ORDER BY quest_count DESC, q.quest_tag ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, (resolved_channel,))
        items: list[m.QuestTagSummary] = []
        for row in rows:
            quest_count = _validation.as_int(row["quest_count"])
            changed_count = _validation.as_int(row["changed_quest_count"])
            new_count = _validation.as_int(row["new_quest_count"])
            status: DialogueChangelogStatus | None = (
                "new"
                if new_count > 0 and new_count == quest_count
                else ("changed" if changed_count > 0 else None)
            )
            if resolved_change == "changed" and status is None:
                continue
            if resolved_change == "new" and status != "new":
                continue
            items.append(
                m.QuestTagSummary(
                    tag=str(row["tag"]),
                    quest_count=quest_count,
                    line_count=_validation.as_int(row["line_count"]),
                    quest_families=_decode_quest_families(row["families_raw"]),
                    changed_quest_count=changed_count,
                    new_quest_count=new_count,
                    changelog_status=status,
                )
            )
        return items

    def changelog_quest_tags(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        quest_family: QuestFamily | None = None,
    ) -> list[m.QuestTagSummary]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        clauses: list[str] = [
            "dcc.channel = ?",
            "q.quest_tag IS NOT NULL",
            _active_cl_sql("dcc", loc_suffix),
        ]
        params: list[object] = [resolved_channel]
        if quest_family is not None:
            _validation.validate_quest_family(quest_family)
            clauses.append("dc.quest_family = ?")
            params.append(quest_family)
        sql = (
            "SELECT q.quest_tag AS tag, COUNT(*) AS quest_count, "
            "COALESCE(SUM(dc.line_count), 0) AS line_count, "
            "GROUP_CONCAT(DISTINCT dc.quest_family) AS families_raw "
            "FROM dialogue_changelog_collections dcc "
            "JOIN dialogue_collections dc ON dc.channel = dcc.channel "
            "AND dc.collection_id = dcc.collection_id "
            "JOIN quests q ON q.channel = dcc.channel AND q.collection_id = dcc.collection_id "
            f"WHERE {' AND '.join(clauses)} "
            "GROUP BY q.quest_tag ORDER BY quest_count DESC, q.quest_tag ASC"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, params)
        return [
            m.QuestTagSummary(
                tag=str(row["tag"]),
                quest_count=_validation.as_int(row["quest_count"]),
                line_count=_validation.as_int(row["line_count"]),
                quest_families=_decode_quest_families(row["families_raw"]),
            )
            for row in rows
        ]

    def changelog_summary_counts(
        self, *, channel: Channel = "REL"
    ) -> m.DialogueChangelogSummaryCounts:
        resolved_channel = self._validate_channel(channel)
        with self._db_conn.acquire() as conn:
            coll_row = conn.execute(
                "SELECT "
                "COALESCE(SUM(CASE WHEN new_line_count_chs > 0 OR modified_line_count_chs > 0 "
                "OR redacted_line_count > 0 THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN new_line_count_en > 0 OR modified_line_count_en > 0 "
                "OR redacted_line_count > 0 THEN 1 ELSE 0 END), 0) "
                "FROM dialogue_changelog_collections WHERE channel = ?",
                (resolved_channel,),
            ).fetchone()
            spk_row = conn.execute(
                "SELECT "
                "COUNT(DISTINCT CASE WHEN s.name_chs != '' "
                "AND (dcs.new_line_count_chs > 0 OR dcs.is_metadata_fallback = 1) "
                "THEN s.name_chs END), "
                "COUNT(DISTINCT CASE WHEN s.name_en != '' "
                "AND (dcs.new_line_count_en > 0 OR dcs.is_metadata_fallback = 1) "
                "THEN s.name_en END) "
                "FROM dialogue_changelog_speakers dcs "
                "JOIN speakers s ON s.speaker_id = dcs.speaker_id "
                "WHERE dcs.channel = ? "
                "AND (dcs.new_line_count_chs > 0 OR dcs.new_line_count_en > 0 "
                "OR dcs.is_metadata_fallback = 1)",
                (resolved_channel,),
            ).fetchone()
        return m.DialogueChangelogSummaryCounts(
            collections_chs=_validation.as_int(coll_row[0]) if coll_row is not None else 0,
            collections_en=_validation.as_int(coll_row[1]) if coll_row is not None else 0,
            added_speakers_chs=_validation.as_int(spk_row[0]) if spk_row is not None else 0,
            added_speakers_en=_validation.as_int(spk_row[1]) if spk_row is not None else 0,
        )

    def get_quest_tag(
        self, tag: str, *, channel: Channel = "REL", locale: Locale = "CHS"
    ) -> m.QuestTagResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        sql = (
            f"SELECT q.quest_id, q.collection_id, dc.quest_family, "
            f"dc.title_{loc_suffix} AS title, q.chapter_id, "
            f"ch.num_{loc_suffix} AS chapter_num, ch.title_{loc_suffix} AS chapter_title, "
            "dc.line_count, dc.conversation_count, dc.redacted_line_count, "
            "COALESCE((SELECT COUNT(*) FROM quest_subtitles qs "
            "WHERE qs.channel = q.channel AND qs.quest_id = q.quest_id), 0) "
            "AS subtitle_count FROM quests q "
            "JOIN dialogue_collections dc ON dc.channel = q.channel "
            "AND dc.collection_id = q.collection_id "
            "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
            "WHERE q.channel = ? AND q.quest_tag IS NOT NULL AND q.quest_tag = ? "
            "ORDER BY q.chapter_id IS NULL ASC, q.chapter_id ASC, "
            "q.chapter_seq_idx ASC, q.quest_id ASC"
        )
        with self._db_conn.acquire() as conn:
            quests = _sql.query_structs(conn, m.QuestTagQuest, sql, (resolved_channel, tag))
        if not quests:
            raise KeyError(f"Quest tag not found: {tag!r}")
        return m.QuestTagResponse(channel=resolved_channel, tag=tag, locale=locale, quests=quests)

    def _changelog_collection_speakers(
        self,
        conn: sqlite3.Connection,
        collection_ids: Sequence[str],
        loc_suffix: str,
        *,
        channel: Channel,
    ) -> tuple[dict[str, list[m.SpeakerLineCount]], dict[str, list[m.SpeakerLineCount]]]:
        if not collection_ids:
            return {}, {}
        new_col = f"new_line_count_{loc_suffix}"
        mod_col = f"modified_line_count_{loc_suffix}"
        sql = (
            f"SELECT collection_id, speaker_id, {new_col}, {mod_col}, is_metadata_fallback "
            "FROM dialogue_changelog_speakers "
            "WHERE channel = ? AND collection_id IN ({ph}) "
            f"AND ({new_col} > 0 OR {mod_col} > 0 OR is_metadata_fallback = 1)"
        )
        raw_rows = [
            (
                str(collection_id),
                _validation.as_int(speaker_id),
                _validation.as_int(new_count),
                _validation.as_int(mod_count),
                bool(is_fallback),
            )
            for collection_id, speaker_id, new_count, mod_count, is_fallback in _sql.iter_chunked(
                conn, sql, collection_ids, prefix=(channel,)
            )
        ]
        if not raw_rows:
            return {}, {}
        needed_ids = {speaker_id for _, speaker_id, _, _, _ in raw_rows}
        names = _fetch_names(conn, "speakers", "speaker_id", needed_ids, loc_suffix)
        added_counts: dict[str, dict[str, int]] = defaultdict(dict)
        added_fallback: dict[str, dict[str, bool]] = defaultdict(dict)
        modified_counts: dict[str, dict[str, int]] = defaultdict(dict)
        for collection_id, speaker_id, new_count, mod_count, is_fallback in raw_rows:
            primary_name = names.get(speaker_id, "")
            if not primary_name:
                continue
            if new_count > 0 or is_fallback:
                coll_added = added_counts[collection_id]
                coll_added[primary_name] = coll_added.get(primary_name, 0) + new_count
                coll_fb = added_fallback[collection_id]
                coll_fb[primary_name] = coll_fb.get(primary_name, False) or is_fallback
            if mod_count > 0:
                coll_mod = modified_counts[collection_id]
                coll_mod[primary_name] = coll_mod.get(primary_name, 0) + mod_count

        added_out = {
            cid: [
                m.SpeakerLineCount(
                    name=name,
                    line_count=count,
                    is_metadata_fallback=is_fb,
                )
                for name, count, is_fb in sorted(
                    (
                        (
                            name,
                            count,
                            count == 0 and added_fallback[cid].get(name, False),
                        )
                        for name, count in counts.items()
                    ),
                    key=lambda item: (item[2], -item[1], item[0]),
                )
            ]
            for cid, counts in added_counts.items()
        }
        modified_out = {
            cid: [
                m.SpeakerLineCount(name=name, line_count=count)
                for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
            ]
            for cid, counts in modified_counts.items()
        }
        return added_out, modified_out

    def changelog(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
        change_kind: ChangeKind | None = None,
    ) -> m.DialogueChangelogResponse:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        if change_kind is not None:
            _validation.validate_change_kind(change_kind)
        cleaned_tag = quest_tag.strip() if quest_tag is not None and quest_tag.strip() else None
        new_col = f"dcc.new_line_count_{loc_suffix}"
        mod_col = f"dcc.modified_line_count_{loc_suffix}"
        filter_clauses, filter_params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        clauses: list[str] = ["dcc.channel = ?", *filter_clauses]
        params: list[object] = [resolved_channel, *filter_params]
        if cleaned_tag is not None:
            clauses.append("q.quest_tag = ?")
            params.append(cleaned_tag)
        if change_kind == "added":
            clauses.append(f"({new_col} > 0 OR dcc.redacted_line_count > 0)")
        elif change_kind == "modified":
            clauses.append(f"{mod_col} > 0")
        else:
            clauses.append(f"({new_col} > 0 OR {mod_col} > 0 OR dcc.redacted_line_count > 0)")
        bounded_sql = ", ".join(f"'{coll_kind}'" for coll_kind in sorted(BOUNDED_COLLECTION_KINDS))
        order_terms = [
            f"CASE WHEN dc.kind IN ({bounded_sql}) THEN 0 ELSE 1 END ASC",
            "dcc.is_new_collection ASC",
        ]
        if change_kind is None:
            order_terms.append(f"CASE WHEN {mod_col} > 0 THEN 0 ELSE 1 END ASC")
        order_terms.extend(
            (
                f"{_case_order_sql('dc.kind', COLLECTION_KIND_ORDER)} ASC",
                f"{_case_order_sql('dc.quest_family', QUEST_FAMILY_PRIORITY)} ASC",
                "dc.sort_order ASC",
                "dc.collection_id ASC",
            )
        )
        sql = (
            f"SELECT dc.collection_id, dc.kind, dc.quest_family, dc.sort_order, dc.source_id, "
            f"dc.title_{loc_suffix} AS title, dc.desc_{loc_suffix} AS desc, "
            f"q.quest_id, q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
            f"ch.title_{loc_suffix} AS chapter_title, q.quest_tag, q.series, "
            "CASE WHEN q.series IS NOT NULL AND q.series > 0 THEN "
            "(SELECT COUNT(*) FROM quests q_sc "
            "WHERE q_sc.channel = q.channel AND q_sc.series = q.series) "
            "ELSE 0 END AS series_quest_count, "
            f"q.activity_id AS quest_activity_id, dc.line_count, dc.conversation_count, "
            "dc.redacted_line_count, "
            "COALESCE((SELECT COUNT(*) FROM quest_subtitles qs "
            "WHERE qs.channel = dcc.channel AND qs.quest_id = q.quest_id), 0) "
            "AS subtitle_count, "
            f"dcc.is_new_collection, {new_col} AS new_line_count, "
            f"{mod_col} AS modified_line_count, "
            "dcc.redacted_line_count AS changelog_redacted_line_count "
            "FROM dialogue_changelog_collections dcc "
            "JOIN dialogue_collections dc ON dc.channel = dcc.channel "
            "AND dc.collection_id = dcc.collection_id "
            "LEFT JOIN quests q ON q.channel = dcc.channel AND q.collection_id = dcc.collection_id "
            "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY {', '.join(order_terms)}"
        )
        with self._db_conn.acquire() as conn:
            rows = _sql.query_dicts(conn, sql, params)
            _fill_activity_titles(conn, self._db_conn, rows, loc_suffix, channel=resolved_channel)
            collection_ids = [str(row["collection_id"]) for row in rows]
            redacted_cids = [
                str(row["collection_id"])
                for row in rows
                if _validation.as_int(row["changelog_redacted_line_count"]) > 0
            ]
            redacted_voiced_map = _redacted_voiced_counts_by_collection(
                conn, redacted_cids, channel=resolved_channel
            )
            redacted_cues_map = _hydrate_redacted_voice_cues_batch(
                conn, redacted_cids, channel=resolved_channel
            )
            added_speakers, modified_speakers = self._changelog_collection_speakers(
                conn, collection_ids, loc_suffix, channel=resolved_channel
            )
        entries: list[m.DialogueChangelogEntry] = []
        for row in rows:
            cid = str(row["collection_id"])
            collection = msgspec.convert(row, m.CollectionSummary, strict=False)
            entries.append(
                m.DialogueChangelogEntry(
                    collection=collection,
                    is_bounded=collection.kind in BOUNDED_COLLECTION_KINDS,
                    is_new_collection=bool(row["is_new_collection"]),
                    activity_id=_validation.opt_int(row.get("activity_id")),
                    activity_title=_opt_str(row.get("activity_title")),
                    new_line_count=_validation.as_int(row["new_line_count"]),
                    modified_line_count=_validation.as_int(row["modified_line_count"]),
                    redacted_line_count=_validation.as_int(row["changelog_redacted_line_count"]),
                    redacted_voiced_line_count=redacted_voiced_map.get(cid, 0),
                    redacted_voice_cues=redacted_cues_map.get(cid, []),
                    added_speakers=added_speakers.get(cid, []),
                    modified_speakers=modified_speakers.get(cid, []),
                )
            )
        from_version = (
            (
                self._manifest.latest_rel
                if self._manifest.latest_rel is not None and self._manifest.latest_beta is not None
                else None
            )
            if resolved_channel == "BETA"
            else self._manifest.previous_rel
        )
        to_version = (
            self._manifest.latest_beta if resolved_channel == "BETA" else self._manifest.latest_rel
        )
        return m.DialogueChangelogResponse(
            channel=resolved_channel,
            locale=locale,
            from_version=from_version,
            to_version=to_version,
            kind=kind,
            quest_family=quest_family,
            quest_tag=cleaned_tag,
            change_kind=change_kind,
            entries=entries,
        )

    def changelog_added_speakers(
        self,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogSpeakerBreakdown]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        cleaned_tag = quest_tag.strip() if quest_tag is not None and quest_tag.strip() else None
        new_col = f"dcs.new_line_count_{loc_suffix}"
        voiced_col = f"dcs.new_voiced_line_count_{loc_suffix}"
        filter_clauses, filter_params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        clauses: list[str] = ["dcs.channel = ?", *filter_clauses]
        params: list[object] = [resolved_channel, *filter_params]
        joins: list[str] = []
        if filter_clauses:
            joins.append(
                "JOIN dialogue_collections dc ON dc.channel = dcs.channel "
                "AND dc.collection_id = dcs.collection_id"
            )
        if cleaned_tag is not None:
            joins.append(
                "JOIN quests q ON q.channel = dcs.channel AND q.collection_id = dcs.collection_id"
            )
            clauses.append("q.quest_tag = ?")
            params.append(cleaned_tag)
        join_sql = f"{' '.join(joins)} " if joins else ""
        clauses.append(f"({new_col} > 0 OR dcs.is_metadata_fallback = 1)")
        sql = (
            f"SELECT dcs.speaker_id, {new_col}, {voiced_col}, dcs.is_metadata_fallback, "
            "dcs.override_variants_json, dcs.title_variants_json "
            "FROM dialogue_changelog_speakers dcs "
            f"{join_sql}WHERE {' AND '.join(clauses)}"
        )
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, params).fetchall()
            raw = [
                (
                    _validation.as_int(row[0]),
                    _validation.as_int(row[1]),
                    _validation.as_int(row[2]),
                    bool(row[3]),
                    str(row[4]),
                    str(row[5]),
                )
                for row in rows
            ]
            return _resolve_breakdowns(
                conn, {0: raw}, loc_suffix, _build_changelog_speaker_breakdown
            ).get(0, [])

    def changelog_speaker_collections(
        self,
        speaker_name: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogSpeakerCollection]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        cleaned = speaker_name.strip()
        if not cleaned:
            return []
        cleaned_tag = quest_tag.strip() if quest_tag is not None and quest_tag.strip() else None
        new_col = f"dcs.new_line_count_{loc_suffix}"
        voiced_col = f"dcs.new_voiced_line_count_{loc_suffix}"
        mod_col = f"dcs.modified_line_count_{loc_suffix}"
        clauses, params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        if cleaned_tag is not None:
            clauses.append("q.quest_tag = ?")
            params.append(cleaned_tag)
        with self._db_conn.acquire() as conn:
            speaker_ids = [
                _validation.as_int(row[0])
                for row in conn.execute(
                    f"SELECT speaker_id FROM speakers WHERE name_{loc_suffix} = ?",
                    (cleaned,),
                )
            ]
            if not speaker_ids:
                return []
            ph = ",".join("?" for _ in speaker_ids)
            all_clauses = ["dcs.channel = ?", f"dcs.speaker_id IN ({ph})", *clauses]
            all_params: list[object] = [resolved_channel, *speaker_ids, *params]
            bounded_sql = ", ".join(
                f"'{coll_kind}'" for coll_kind in sorted(BOUNDED_COLLECTION_KINDS)
            )
            sql = (
                f"SELECT dc.collection_id, dc.kind, "
                f"CASE WHEN dc.kind IN ({bounded_sql}) THEN 1 ELSE 0 END AS is_bounded, "
                f"dc.quest_family, dc.title_{loc_suffix} AS title, "
                f"q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
                f"ch.title_{loc_suffix} AS chapter_title, "
                f"COALESCE(dcc.is_new_collection, 0) AS is_new_collection, "
                f"SUM({new_col}) AS new_line_count, "
                f"SUM({voiced_col}) AS new_voiced_line_count, "
                f"SUM({mod_col}) AS modified_line_count, "
                "COALESCE(dcc.redacted_line_count, 0) AS redacted_line_count "
                "FROM dialogue_changelog_speakers dcs "
                "JOIN dialogue_collections dc ON dc.channel = dcs.channel "
                "AND dc.collection_id = dcs.collection_id "
                "LEFT JOIN dialogue_changelog_collections dcc "
                "ON dcc.channel = dc.channel AND dcc.collection_id = dc.collection_id "
                "LEFT JOIN quests q ON q.channel = dc.channel "
                "AND q.collection_id = dc.collection_id "
                "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
                f"WHERE {' AND '.join(all_clauses)} "
                "GROUP BY dc.collection_id "
                f"HAVING SUM({new_col}) > 0 OR SUM({mod_col}) > 0 "
                "OR MAX(dcs.is_metadata_fallback) = 1 "
                "ORDER BY new_line_count DESC, modified_line_count DESC, "
                "redacted_line_count DESC, is_bounded DESC, dc.sort_order ASC, dc.collection_id ASC"
            )
            return _sql.query_structs(conn, m.ChangelogSpeakerCollection, sql, all_params)

    def has_changelog_redacted_voice_cues(self, *, channel: Channel = "REL") -> bool:
        resolved_channel = self._validate_channel(channel)
        with self._db_conn.acquire() as conn:
            row = conn.execute(
                "SELECT 1 FROM redacted_collection_voice_cues rvc "
                "JOIN dialogue_changelog_collections dcc "
                "ON dcc.channel = rvc.channel AND dcc.collection_id = rvc.collection_id "
                "WHERE rvc.channel = ? AND dcc.redacted_line_count > 0 LIMIT 1",
                (resolved_channel,),
            ).fetchone()
        return row is not None

    def changelog_redacted_voice_cues(
        self,
        *,
        channel: Channel = "REL",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogRedactedVoiceCue]:
        resolved_channel = self._validate_channel(channel)
        cleaned_tag = quest_tag.strip() if quest_tag is not None and quest_tag.strip() else None
        filter_clauses, filter_params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        clauses: list[str] = [
            "rvc.channel = ?",
            "dcc.redacted_line_count > 0",
            *filter_clauses,
        ]
        params: list[object] = [resolved_channel, *filter_params]
        joins: list[str] = [
            (
                "JOIN dialogue_changelog_collections dcc "
                "ON dcc.channel = rvc.channel AND dcc.collection_id = rvc.collection_id"
            )
        ]
        if filter_clauses:
            joins.append(
                "JOIN dialogue_collections dc ON dc.channel = rvc.channel "
                "AND dc.collection_id = rvc.collection_id"
            )
        if cleaned_tag is not None:
            joins.append(
                "JOIN quests q ON q.channel = rvc.channel AND q.collection_id = rvc.collection_id"
            )
            clauses.append("q.quest_tag = ?")
            params.append(cleaned_tag)
        sql = (
            "SELECT rvc.voice_dir, rvc.voice_token, "
            "SUM(rvc.voiced_line_count) AS voiced_line_count, "
            "COUNT(DISTINCT rvc.collection_id) AS collection_count, "
            "MIN(rvc.sample_file) AS sample_file "
            "FROM redacted_collection_voice_cues rvc "
            f"{' '.join(joins)} "
            f"WHERE {' AND '.join(clauses)} "
            "GROUP BY rvc.voice_dir, rvc.voice_token "
            "ORDER BY voiced_line_count DESC, collection_count DESC, "
            "rvc.voice_dir ASC, rvc.voice_token ASC"
        )
        with self._db_conn.acquire() as conn:
            return _sql.query_structs(conn, m.ChangelogRedactedVoiceCue, sql, params)

    def changelog_redacted_voice_collections(
        self,
        voice_dir: str,
        voice_token: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        kind: CollectionKind | None = None,
        quest_family: QuestFamily | None = None,
        quest_tag: str | None = None,
    ) -> list[m.ChangelogRedactedVoiceCollection]:
        resolved_channel = self._validate_channel(channel)
        loc_suffix = _validation.locale_suffix(locale)
        cleaned_dir = voice_dir.strip()
        cleaned_token = voice_token.strip()
        if not cleaned_dir and not cleaned_token:
            return []
        cleaned_tag = quest_tag.strip() if quest_tag is not None and quest_tag.strip() else None
        filter_clauses, filter_params = _sql.collection_filter_sql(kind, quest_family, prefix="dc.")
        clauses: list[str] = [
            "rvc.channel = ?",
            "rvc.voice_dir = ?",
            "rvc.voice_token = ?",
            "dcc.redacted_line_count > 0",
            *filter_clauses,
        ]
        params: list[object] = [resolved_channel, cleaned_dir, cleaned_token, *filter_params]
        if cleaned_tag is not None:
            clauses.append("q.quest_tag = ?")
            params.append(cleaned_tag)
        bounded_sql = ", ".join(f"'{coll_kind}'" for coll_kind in sorted(BOUNDED_COLLECTION_KINDS))
        sql = (
            f"SELECT dc.collection_id, dc.kind, "
            f"CASE WHEN dc.kind IN ({bounded_sql}) THEN 1 ELSE 0 END AS is_bounded, "
            f"dc.quest_family, dc.title_{loc_suffix} AS title, "
            f"q.chapter_id, ch.num_{loc_suffix} AS chapter_num, "
            f"ch.title_{loc_suffix} AS chapter_title, "
            "COALESCE(dcc.is_new_collection, 0) AS is_new_collection, "
            "rvc.voiced_line_count, "
            "COALESCE(dcc.redacted_line_count, 0) AS redacted_line_count "
            "FROM redacted_collection_voice_cues rvc "
            "JOIN dialogue_changelog_collections dcc "
            "ON dcc.channel = rvc.channel AND dcc.collection_id = rvc.collection_id "
            "JOIN dialogue_collections dc ON dc.channel = rvc.channel "
            "AND dc.collection_id = rvc.collection_id "
            "LEFT JOIN quests q ON q.channel = dc.channel AND q.collection_id = dc.collection_id "
            "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY rvc.voiced_line_count DESC, redacted_line_count DESC, "
            "is_bounded DESC, dc.sort_order ASC, dc.collection_id ASC"
        )
        with self._db_conn.acquire() as conn:
            return _sql.query_structs(conn, m.ChangelogRedactedVoiceCollection, sql, params)

    def autocomplete_speakers(
        self,
        query: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        limit: int | None = 20,
    ) -> list[m.SpeakerSummary]:
        resolved_channel = self._validate_channel(channel)
        return self._autocomplete.autocomplete_speakers(
            query, channel=resolved_channel, locale=locale, limit=limit
        )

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
        resolved_channel = self._validate_channel(channel)
        return self._autocomplete.autocomplete_collections(
            query,
            channel=resolved_channel,
            locale=locale,
            kind=kind,
            quest_family=quest_family,
            limit=limit,
            include_series=include_series,
        )
