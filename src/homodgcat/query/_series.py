from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence

import msgspec

from homodgcat.core.types import (
    QUEST_FAMILY_PRIORITY,
    Channel,
    DialogueChangelogStatus,
    QuestFamily,
)
from homodgcat.query import _sql, _validation

_CN_DIGITS: dict[str, int] = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_ACT_EXACT_RANK: dict[str, tuple[int, int]] = {
    "序章": (0, 0),
    "序曲": (0, 1),
    "序幕": (0, 2),
    "序奏": (0, 3),
    "报幕": (0, 4),
    "始夜": (1, 1),
    "继夜": (1, 2),
    "终夜": (1, 3),
    "后夜": (1, 4),
    "上": (1, 1),
    "中": (1, 2),
    "下": (1, 3),
    "幕间": (2, 0),
    "终章": (3, 0),
    "终局": (3, 1),
    "尾声": (3, 2),
    "后日谈": (3, 3),
}
_DI_ACT_RE = re.compile(r"^第([一二三四五六七八九十]+)")
_QI_ACT_RE = re.compile(r"^其([一二三四五六七八九十]+)$")


class SeriesQuestRecord(msgspec.Struct, frozen=True, kw_only=True):
    series_id: int
    quest_id: int
    collection_id: str
    quest_family: QuestFamily
    sort_order: int
    title: str
    title_norm: str
    desc: str
    chapter_id: int | None
    chapter_quest_family: QuestFamily | None
    chapter_seq_idx: int
    chapter_num: str | None
    chapter_num_chs: str
    chapter_title: str | None
    chapter_image_title: str | None
    chapter_group_id: int | None
    quest_tag: str | None
    activity_id: int | None
    line_count: int
    conversation_count: int
    redacted_line_count: int
    subtitle_count: int
    is_cl_active: bool
    is_cl_new: bool


class SeriesCatalogEntry(msgspec.Struct, frozen=True, kw_only=True):
    series_id: int
    title: str
    quest_families: list[QuestFamily]
    quests: list[SeriesQuestRecord]
    chapter_ids: list[int]
    activity_ids: list[int]
    line_count: int
    conversation_count: int
    redacted_line_count: int
    quest_titles: list[str]
    changelog_status: DialogueChangelogStatus | None
    min_sort_order: int


def _parse_cn_number(token: str) -> int | None:
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    if token.startswith("十") and len(token) == 2 and token[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[token[1]]
    return None


def _split_chapter_num(num_chs: str) -> tuple[str, str]:
    cleaned = num_chs.strip()
    if not cleaned:
        return "", ""
    if " " in cleaned:
        prefix, suffix = cleaned.rsplit(" ", 1)
        return prefix.strip(), suffix.strip()
    if "·" in cleaned:
        prefix, suffix = cleaned.rsplit("·", 1)
        return prefix.strip(), suffix.strip()
    return "", cleaned


def _chapter_act_rank(suffix: str) -> tuple[int, int]:
    if suffix in _ACT_EXACT_RANK:
        return _ACT_EXACT_RANK[suffix]
    if (match := _DI_ACT_RE.match(suffix)) is not None and (
        num := _parse_cn_number(match.group(1))
    ) is not None:
        return (1, num)
    if (match := _QI_ACT_RE.match(suffix)) is not None and (
        num := _parse_cn_number(match.group(1))
    ) is not None:
        return (1, num)
    return (1, 999)


def order_chapter_rows(rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    by_family: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        by_family[str(row["quest_family"])].append(row)
    ordered_families = sorted(
        by_family,
        key=lambda fam: QUEST_FAMILY_PRIORITY.get(fam, len(QUEST_FAMILY_PRIORITY)),
    )
    result: list[dict[str, object]] = []
    for fam in ordered_families:
        fam_rows = by_family[fam]
        prefix_gids: dict[str, set[int]] = defaultdict(set)
        for row in fam_rows:
            prefix, _ = _split_chapter_num(str(row.get("_num_chs", "")))
            gid = _validation.opt_int(row.get("group_id"))
            if prefix and gid is not None:
                prefix_gids[prefix].add(gid)
        groups: dict[tuple[str, int | str], list[tuple[dict[str, object], str]]] = defaultdict(list)
        for row in fam_rows:
            cid = _validation.as_int(row["chapter_id"])
            gid = _validation.opt_int(row.get("group_id"))
            prefix, suffix = _split_chapter_num(str(row.get("_num_chs", "")))
            gids_for_prefix = prefix_gids.get(prefix) if prefix else None
            key: tuple[str, int | str]
            if gid is not None:
                key = ("gid", gid)
            elif prefix and gids_for_prefix and len(gids_for_prefix) == 1:
                key = ("gid", next(iter(gids_for_prefix)))
            elif prefix and not gids_for_prefix:
                key = ("pfx", prefix)
            else:
                key = ("ch", cid)
            groups[key].append((row, suffix))

        def _group_sort_key(
            item: tuple[tuple[str, int | str], list[tuple[dict[str, object], str]]],
        ) -> tuple[int, int]:
            gkey, members = item
            min_cid = min(_validation.as_int(member_row["chapter_id"]) for member_row, _ in members)
            anchor = gkey[1] if gkey[0] == "gid" and isinstance(gkey[1], int) else min_cid
            return (anchor, min_cid)

        for _, members in sorted(groups.items(), key=_group_sort_key):
            members.sort(
                key=lambda pair: (
                    _chapter_act_rank(pair[1]),
                    _validation.as_int(pair[0]["chapter_id"]),
                )
            )
            result.extend(member_row for member_row, _ in members)
    return result


def derive_series_title(
    chapter_titles: Sequence[str],
    activity_titles: Sequence[str],
    chapter_image_titles: Sequence[str],
    quest_titles: Sequence[str],
) -> str:
    unique_ch = {title.strip() for title in chapter_titles if title.strip()}
    if len(unique_ch) == 1:
        return next(iter(unique_ch))
    unique_act = {title.strip() for title in activity_titles if title.strip()}
    if len(unique_act) == 1:
        return next(iter(unique_act))
    unique_img = {title.strip() for title in chapter_image_titles if title.strip()}
    if len(unique_img) == 1:
        return next(iter(unique_img))
    non_empty_quests = [title.strip() for title in quest_titles if title.strip()]
    for title in non_empty_quests:
        if "$HIDDEN" not in title and "$UNRELEASED" not in title:
            return title
    return non_empty_quests[0] if non_empty_quests else ""


def _active_cl_sql(alias: str, loc_suffix: str) -> str:
    return (
        f"({alias}.new_line_count_{loc_suffix} > 0 "
        f"OR {alias}.modified_line_count_{loc_suffix} > 0 "
        f"OR {alias}.redacted_line_count > 0)"
    )


def _opt_nonempty(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def load_series_catalog(
    conn: sqlite3.Connection,
    *,
    channel: Channel,
    loc_suffix: str,
    series_id: int | None = None,
    include_changelog: bool = False,
    include_subtitles: bool = False,
    quest_activities: Mapping[int, tuple[int, ...]] | None = None,
) -> list[SeriesCatalogEntry]:
    cl_col = (
        f", CASE WHEN dcc.collection_id IS NOT NULL AND {_active_cl_sql('dcc', loc_suffix)} "
        "THEN 1 ELSE 0 END AS is_cl_active, "
        "COALESCE(dcc.is_new_collection, 0) AS is_cl_new "
        if include_changelog
        else ", 0 AS is_cl_active, 0 AS is_cl_new "
    )
    cl_join = (
        " LEFT JOIN dialogue_changelog_collections dcc "
        "ON dcc.channel = dc.channel AND dcc.collection_id = dc.collection_id"
        if include_changelog
        else ""
    )
    sub_col = (
        "COALESCE((SELECT COUNT(*) FROM quest_subtitles qs "
        "WHERE qs.channel = q.channel AND qs.quest_id = q.quest_id), 0) AS subtitle_count"
        if include_subtitles
        else "0 AS subtitle_count"
    )
    clauses = ["q.channel = ?", "q.series IS NOT NULL", "q.series > 0"]
    params: list[object] = [channel]
    if series_id is not None:
        clauses.append("q.series = ?")
        params.append(series_id)
    sql = (
        f"SELECT q.series AS series_id, q.quest_id, q.collection_id, dc.quest_family, "
        f"dc.sort_order, dc.title_{loc_suffix} AS title, dc.title_{loc_suffix}_norm AS title_norm, "
        f"dc.desc_{loc_suffix} AS desc, q.chapter_id, ch.quest_family AS chapter_quest_family, "
        f"q.chapter_seq_idx, ch.num_{loc_suffix} AS chapter_num, "
        f"COALESCE(ch.num_chs, '') AS chapter_num_chs, "
        f"ch.title_{loc_suffix} AS chapter_title, "
        f"ch.image_title_{loc_suffix} AS chapter_image_title, "
        "ch.group_id AS chapter_group_id, q.quest_tag, q.activity_id, "
        "dc.line_count, dc.conversation_count, dc.redacted_line_count, "
        f"{sub_col}"
        f"{cl_col}"
        "FROM quests q "
        "JOIN dialogue_collections dc ON dc.channel = q.channel "
        "AND dc.collection_id = q.collection_id "
        "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id"
        f"{cl_join} "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY q.series ASC, q.chapter_id IS NULL ASC, q.chapter_id ASC, "
        "q.chapter_seq_idx ASC, q.quest_id ASC"
    )
    rows = _sql.query_dicts(conn, sql, params)
    if not rows:
        return []

    by_series: dict[int, list[SeriesQuestRecord]] = defaultdict(list)
    for row in rows:
        sid = _validation.as_int(row["series_id"])
        raw_ch_fam = row.get("chapter_quest_family")
        ch_fam = (
            msgspec.convert(raw_ch_fam, QuestFamily)
            if isinstance(raw_ch_fam, str) and raw_ch_fam
            else None
        )
        by_series[sid].append(
            SeriesQuestRecord(
                series_id=sid,
                quest_id=_validation.as_int(row["quest_id"]),
                collection_id=str(row["collection_id"]),
                quest_family=msgspec.convert(row["quest_family"], QuestFamily),
                sort_order=_validation.as_int(row["sort_order"]),
                title=str(row["title"]),
                title_norm=str(row["title_norm"]),
                desc=str(row["desc"]),
                chapter_id=_validation.opt_int(row["chapter_id"]),
                chapter_quest_family=ch_fam,
                chapter_seq_idx=_validation.as_int(row["chapter_seq_idx"]),
                chapter_num=_opt_nonempty(row["chapter_num"]),
                chapter_num_chs=str(row["chapter_num_chs"]),
                chapter_title=_opt_nonempty(row["chapter_title"]),
                chapter_image_title=_opt_nonempty(row["chapter_image_title"]),
                chapter_group_id=_validation.opt_int(row["chapter_group_id"]),
                quest_tag=_opt_nonempty(row["quest_tag"]),
                activity_id=_validation.opt_int(row["activity_id"]),
                line_count=_validation.as_int(row["line_count"]),
                conversation_count=_validation.as_int(row["conversation_count"]),
                redacted_line_count=_validation.as_int(row["redacted_line_count"]),
                subtitle_count=_validation.as_int(row["subtitle_count"]),
                is_cl_active=bool(row.get("is_cl_active")),
                is_cl_new=bool(row.get("is_cl_new")),
            )
        )

    multi_series = {sid: quests for sid, quests in by_series.items() if len(quests) >= 2}
    if not multi_series:
        return []

    all_chapter_ids: set[int] = set()
    all_quest_ids: set[int] = set()
    direct_act_ids: set[int] = set()
    for quests in multi_series.values():
        for q in quests:
            all_quest_ids.add(q.quest_id)
            if q.chapter_id is not None:
                all_chapter_ids.add(q.chapter_id)
            if q.activity_id is not None:
                direct_act_ids.add(q.activity_id)

    chapter_act_links: dict[int, list[int]] = defaultdict(list)
    if all_chapter_ids:
        ch_link_sql = (
            "SELECT target_id, activity_id FROM activity_links "
            "WHERE channel = ? AND target_kind = 'chapter' AND target_id IN ({ph}) "
            "ORDER BY activity_id ASC"
        )
        for target_id, act_id in _sql.iter_chunked(
            conn, ch_link_sql, [str(cid) for cid in sorted(all_chapter_ids)], prefix=(channel,)
        ):
            chapter_act_links[int(str(target_id))].append(_validation.as_int(act_id))

    quest_act_links: dict[int, list[int]] = defaultdict(list)
    if quest_activities is not None:
        for qid in all_quest_ids:
            if linked := quest_activities.get(qid):
                quest_act_links[qid].extend(linked)
    elif all_quest_ids:
        q_link_sql = (
            "SELECT target_id, activity_id FROM activity_links "
            "WHERE channel = ? AND target_kind = 'quest' AND target_id IN ({ph}) "
            "ORDER BY activity_id ASC"
        )
        for target_id, act_id in _sql.iter_chunked(
            conn, q_link_sql, [str(qid) for qid in sorted(all_quest_ids)], prefix=(channel,)
        ):
            quest_act_links[int(str(target_id))].append(_validation.as_int(act_id))

    all_act_ids: set[int] = set(direct_act_ids)
    for acts in chapter_act_links.values():
        all_act_ids.update(acts)
    for acts in quest_act_links.values():
        all_act_ids.update(acts)

    act_names: dict[int, str] = {}
    if all_act_ids:
        act_sql = (
            f"SELECT activity_id, name_{loc_suffix} FROM activities "
            "WHERE channel = ? AND activity_id IN ({ph})"
        )
        for act_id, name in _sql.iter_chunked(
            conn, act_sql, sorted(all_act_ids), prefix=(channel,)
        ):
            act_names[_validation.as_int(act_id)] = str(name)

    entries: list[SeriesCatalogEntry] = []
    for sid, raw_quests in multi_series.items():
        chapter_meta: dict[int, dict[str, object]] = {}
        for q in raw_quests:
            if q.chapter_id is not None and q.chapter_id not in chapter_meta:
                chapter_meta[q.chapter_id] = {
                    "chapter_id": q.chapter_id,
                    "quest_family": q.chapter_quest_family or q.quest_family,
                    "group_id": q.chapter_group_id,
                    "_num_chs": q.chapter_num_chs,
                    "title": q.chapter_title or "",
                    "image_title": q.chapter_image_title or "",
                }
        ordered_chapters = order_chapter_rows(list(chapter_meta.values()))
        chapter_rank = {
            _validation.as_int(ch_row["chapter_id"]): idx
            for idx, ch_row in enumerate(ordered_chapters)
        }
        ordered_chapter_ids = [
            _validation.as_int(ch_row["chapter_id"]) for ch_row in ordered_chapters
        ]
        ordered_quests = sorted(
            raw_quests,
            key=lambda q: (
                0 if q.chapter_id is not None else 1,
                chapter_rank.get(q.chapter_id, 0) if q.chapter_id is not None else 0,
                q.chapter_seq_idx,
                q.quest_id,
            ),
        )
        series_act_ids: set[int] = set()
        for q in ordered_quests:
            if q.activity_id is not None:
                series_act_ids.add(q.activity_id)
            series_act_ids.update(quest_act_links.get(q.quest_id, ()))
        for cid in ordered_chapter_ids:
            series_act_ids.update(chapter_act_links.get(cid, ()))
        sorted_act_ids = sorted(series_act_ids)

        ch_titles = [str(ch_row["title"]) for ch_row in ordered_chapters]
        ch_img_titles = [str(ch_row["image_title"]) for ch_row in ordered_chapters]
        act_titles = [act_names.get(aid, "") for aid in sorted_act_ids]
        quest_titles_ordered: list[str] = []
        seen_titles: set[str] = set()
        for q in ordered_quests:
            cleaned = q.title.strip()
            if cleaned and cleaned not in seen_titles:
                seen_titles.add(cleaned)
                quest_titles_ordered.append(cleaned)

        title = derive_series_title(
            ch_titles,
            act_titles,
            ch_img_titles,
            [q.title for q in ordered_quests],
        )
        families = sorted(
            {q.quest_family for q in ordered_quests},
            key=lambda fam: QUEST_FAMILY_PRIORITY.get(fam, len(QUEST_FAMILY_PRIORITY)),
        )
        has_active_change = any(q.is_cl_active for q in ordered_quests)
        if not has_active_change:
            series_status: DialogueChangelogStatus | None = None
        else:
            content_quests = [
                q for q in ordered_quests if q.line_count > 0 or q.redacted_line_count > 0
            ]
            all_content_new = bool(content_quests) and all(q.is_cl_new for q in content_quests)
            series_status = "new" if all_content_new else "changed"
        entries.append(
            SeriesCatalogEntry(
                series_id=sid,
                title=title,
                quest_families=families,
                quests=ordered_quests,
                chapter_ids=ordered_chapter_ids,
                activity_ids=sorted_act_ids,
                line_count=sum(q.line_count for q in ordered_quests),
                conversation_count=sum(q.conversation_count for q in ordered_quests),
                redacted_line_count=sum(q.redacted_line_count for q in ordered_quests),
                quest_titles=quest_titles_ordered,
                changelog_status=series_status,
                min_sort_order=min(q.sort_order for q in ordered_quests),
            )
        )

    entries.sort(
        key=lambda entry: (
            QUEST_FAMILY_PRIORITY.get(entry.quest_families[0], len(QUEST_FAMILY_PRIORITY))
            if entry.quest_families
            else len(QUEST_FAMILY_PRIORITY),
            entry.min_sort_order,
            entry.series_id,
        )
    )
    return entries
