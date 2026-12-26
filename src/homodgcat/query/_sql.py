from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from typing import cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core import types as ct
from homodgcat.core.diff import compute_diff_blocks, decode_diff_json
from homodgcat.core.ruby import RubyAnnotation, decode_ruby_annotations
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily
from homodgcat.query import models as m

IN_CHUNK_SIZE = 500
DEFAULT_QUERY_LIMITS = m.QueryLimits()
_INT_LIST_DEC = msgspec.json.Decoder(list[int])
CHANGE_KINDS: tuple[ct.ChangeKind, ...] = ("added", "modified")
DIALOGUE_CHANGE_FILTERS: tuple[ct.DialogueChangeFilter, ...] = ("all", "changed", "new")
EXCEL_CHANGE_KINDS: tuple[ct.ExcelChangeKind, ...] = ("added", "modified", "removed")
J_DC = (
    "JOIN dialogue_collections dc ON dc.channel = {a}.channel "
    "AND dc.collection_id = {a}.collection_id"
)
J_DCC = (
    "JOIN dialogue_changelog_collections dcc ON dcc.channel = {a}.channel "
    "AND dcc.collection_id = {a}.collection_id"
)
J_QC = (
    "LEFT JOIN quests q ON q.channel = {a}.channel AND q.collection_id = {a}.collection_id "
    "LEFT JOIN chapters ch ON ch.channel = q.channel AND ch.chapter_id = q.chapter_id"
)
SUB_CNT = (
    "COALESCE((SELECT COUNT(*) FROM quest_subtitles qs "
    "WHERE qs.channel = {a}.channel AND qs.quest_id = q.quest_id), 0) AS subtitle_count"
)

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _ObjSeq = Sequence[object]
type _OldPair = tuple[str, str] | None
type _HlOut = tuple[list[m.HighlightSpan], list[m.RubyHighlight]]
type _HlFn = Callable[[str, Sequence[RubyAnnotation]], _HlOut]


class ResolvedTextFilter(msgspec.Struct, frozen=True):
    channel: Channel
    include_history: bool = False
    text_sources: tuple[ct.TextSource, ...] = ()
    first_seen_kind: ct.FirstSeenKind = "value"
    first_seen_min_code: int | None = None
    first_seen_max_code: int | None = None
    ref_kinds: tuple[ct.RefKind, ...] = ()
    excel_filename: str | None = None
    speaker_name: str | None = None
    talk_role_id: str | None = None
    collection_id: str | None = None
    chapter_id: int | None = None
    activity_id: int | None = None
    secondary_locale: Locale | None = None
    speaker_ids: tuple[int, ...] | None = None
    changelog_channel: Channel | None = None
    changelog_kind: ct.ChangeKind | None = None
    changelog_old_doc_id: int | None = None


def check_enum[T: str](value: T, allowed: Collection[str], name: str) -> T:
    if value not in allowed:
        raise ValueError(f"Unsupported {name} {value!r}; expected one of {allowed}")
    return value


def validate_channel(value: Channel, *, has_beta: bool = True) -> Channel:
    ch = check_enum(value, ct.CHANNELS, "channel")
    if ch == "BETA" and not has_beta:
        raise ValueError("Bundle does not contain BETA channel data")
    return ch


def validate_locale(value: Locale) -> Locale:
    return check_enum(value, ct.LOCALES, "locale")


def validate_secondary_locale(value: Locale | None, primary: Locale | None = None) -> Locale | None:
    if value is not None and validate_locale(value) == primary:
        raise ValueError(f"secondary_locale cannot equal locale ({primary!r})")
    return value


def validate_bound(value: int | None, max_val: int | None, name: str = "limit") -> None:
    if value is None:
        if max_val is not None:
            raise ValueError(f"{name} cannot be None when max is {max_val}")
    elif value < 0:
        raise ValueError(f"{name} must be non-negative")
    elif max_val is not None and value > max_val:
        raise ValueError(f"{name} cannot exceed {max_val}")


def manifest_versions(mn: bm.Manifest, ch: Channel) -> tuple[str | None, str | None]:
    if ch == "BETA":
        return (mn.latest_rel, mn.latest_beta) if mn.latest_rel and mn.latest_beta else (None, None)
    return mn.previous_rel, mn.latest_rel


def as_int(v: object) -> int:
    return v if isinstance(v, int) else int(str(v))


def opt_int(v: object) -> int | None:
    return None if v is None else as_int(v)


def decode_int_list(raw: str) -> list[int]:
    return _INT_LIST_DEC.decode(raw) if raw else []


def slice_page[T](items: Sequence[T], offset: int, limit: int | None) -> list[T]:
    return list(items[offset:] if limit is None else items[offset : offset + limit])


def sql_in(col: str, n: int) -> str:
    return f"{col} = ?" if n == 1 else f"{col} IN ({','.join('?' * n)})"


def scalar_int(conn: _Conn, sql: str, params: _ObjSeq = ()) -> int:
    return as_int(r[0]) if (r := conn.execute(sql, params).fetchone()) is not None else 0


def _chunks[T: (int, str)](
    sql: str, vals: Sequence[T], pfx: _ObjSeq, sfx: _ObjSeq
) -> Iterator[tuple[str, list[object]]]:
    items = list(dict.fromkeys(vals))
    for i in range(0, len(items), IN_CHUNK_SIZE):
        c = items[i : i + IN_CHUNK_SIZE]
        yield sql.replace("{ph}", ",".join("?" * len(c))), [*pfx, *c, *sfx]


def iter_chunked[T: (int, str)](
    conn: _Conn, sql: str, vals: Sequence[T], pfx: _ObjSeq = (), sfx: _ObjSeq = ()
) -> Iterator[tuple[object, ...]]:
    for q, p in _chunks(sql, vals, pfx, sfx):
        yield from cast("Iterator[tuple[object, ...]]", conn.execute(q, p))


def query_dicts(conn: _Conn, sql: str, params: _ObjSeq = ()) -> list[_Row]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur]


def chunked_dicts[T: (int, str)](
    conn: _Conn, sql: str, vals: Sequence[T], pfx: _ObjSeq = (), sfx: _ObjSeq = ()
) -> list[_Row]:
    return [r for q, p in _chunks(sql, vals, pfx, sfx) for r in query_dicts(conn, q, p)]


def conv[T: msgspec.Struct](cls: type[T], row: Mapping[str, object]) -> T:
    return msgspec.convert(row, cls, strict=False)


def convert_rows[T: msgspec.Struct](cls: type[T], rows: Sequence[Mapping[str, object]]) -> list[T]:
    return [conv(cls, r) for r in rows]


def query_structs[T: msgspec.Struct](
    conn: _Conn, cls: type[T], sql: str, ps: _ObjSeq = ()
) -> list[T]:
    return convert_rows(cls, query_dicts(conn, sql, ps))


def active_cl_sql(a: str, loc: str) -> str:
    return (
        f"({a}.new_line_count_{loc} > 0 OR {a}.modified_line_count_{loc} > 0 "
        f"OR {a}.redacted_line_count > 0)"
    )


def fetch_names(
    conn: _Conn,
    tbl: str,
    col: str,
    ids: Collection[int],
    loc: str,
    sec: str | None = None,
    ch: Channel | None = None,
) -> dict[int, tuple[str, str | None]]:
    if not ids:
        return {}
    sc, cc = (f", name_{sec}" if sec else ""), ("channel = ? AND " if ch else "")
    sql = f"SELECT {col}, name_{loc}{sc} FROM {tbl} WHERE {cc}{col} IN ({{ph}})"
    return {
        as_int(r[0]): (str(r[1]), str(r[2]) if sec else None)
        for r in iter_chunked(conn, sql, sorted(ids), (ch,) if ch else ())
    }


def collection_filter_sql(
    kind: CollectionKind | None, fam: QuestFamily | None, pfx: str = ""
) -> tuple[list[str], list[str]]:
    cls, ps = list[str](), list[str]()
    if kind is not None:
        cls.append(f"{pfx}kind = ?")
        ps.append(check_enum(kind, ct.COLLECTION_KIND_ORDER, "kind"))
    if fam is not None:
        cls.append(f"{pfx}quest_family = ?")
        ps.append(check_enum(fam, ct.QUEST_FAMILIES, "quest_family"))
    return cls, ps


def ref_filter_sql(
    rf: ResolvedTextFilter, channel: Channel | None = None, *, is_sub: bool = False
) -> tuple[list[str], list[int | str]]:
    ch = rf.channel if channel is None else channel
    if is_sub and (rf.speaker_ids is not None or rf.talk_role_id is not None):
        return ["0 = 1"], []
    cls, ps = list[str](), list[int | str]()
    if not is_sub:
        if (sids := rf.speaker_ids) is not None:
            if not sids:
                cls.append("0 = 1")
            else:
                op = sql_in("", len(sids))
                cls.append(
                    f"(dl.speaker_id{op} OR dl.override_speaker_id{op} OR dl.title_speaker_id{op})"
                )
                ps.extend((*sids,) * 3)
        if rf.talk_role_id is not None:
            cls.append("dl.talk_role_id = ?")
            ps.append(rf.talk_role_id)
    if rf.collection_id is not None:
        cls.append(f"{'q' if is_sub else 'dl'}.collection_id = ?")
        ps.append(rf.collection_id)
    qex = (
        "EXISTS (SELECT 1 FROM quests q WHERE q.channel = ? "
        "AND q.collection_id = dl.collection_id AND {})"
    )
    if (cid := rf.chapter_id) is not None:
        cls.append("q.chapter_id = ?" if is_sub else qex.format("q.chapter_id = ?"))
        ps.extend((cid,) if is_sub else (ch, cid))
    if (aid := rf.activity_id) is not None:
        al = "SELECT 1 FROM activity_links al WHERE al.channel = ? AND al.activity_id = ?"
        a_sql = (
            f"(q.activity_id = ? OR EXISTS ({al} AND al.target_kind = 'quest' "
            "AND al.target_id = CAST(q.quest_id AS TEXT)) OR (q.chapter_id IS NOT NULL "
            f"AND EXISTS ({al} AND al.target_kind = 'chapter' "
            "AND al.target_id = CAST(q.chapter_id AS TEXT))))"
        )
        a_p: tuple[int | str, ...] = (aid, ch, aid, ch, aid)
        cls.append(
            a_sql
            if is_sub
            else f"(dl.collection_id = 'activity_talk:' || ? OR {qex.format(a_sql)})"
        )
        ps.extend(a_p if is_sub else (aid, ch, *a_p))
    if cls:
        cls.insert(0, "q.channel = ?" if is_sub else f"dl.in_{ch.lower()} = 1")
        if is_sub:
            ps.insert(0, ch)
    return cls, ps


def fetch_old_texts(conn: _Conn, doc_ids: Sequence[int]) -> dict[int, tuple[str, str]]:
    if not doc_ids:
        return {}
    sql = "SELECT doc_id, text, ruby_json FROM distinct_texts WHERE doc_id IN ({ph})"
    return {as_int(d): (str(t), str(rj)) for d, t, rj in iter_chunked(conn, sql, doc_ids)}


def build_hit_change(
    kind: object,
    oid: int | None,
    new_t: str,
    loc: Locale,
    old: _OldPair,
    dj: str,
    hl_fn: _HlFn | None = None,
) -> m.HitChange | None:
    if kind == "added":
        return m.AddedChange()
    if kind != "modified" or oid is None:
        return None
    rub = decode_ruby_annotations(old[1]) if old and old[1] else []
    diff = (
        decode_diff_json(dj)
        if dj
        else (compute_diff_blocks(old[0], new_t, locale=loc) if old else [])
    )
    thl, rhl = hl_fn(old[0], rub) if hl_fn and old else ([], [])
    return m.ModifiedChange(
        old_doc_id=oid, old_rubies=rub, diff=diff, old_text_highlights=thl, old_ruby_highlights=rhl
    )
