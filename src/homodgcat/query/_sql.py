from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from typing import cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import types as ct
from homodgcat.core.diff import compute_diff_blocks, decode_diff_json
from homodgcat.core.ruby import RubyAnnotation, decode_ruby_annotations
from homodgcat.core.types import Channel, CollectionKind, Locale, QuestFamily
from homodgcat.query import models as m

IN_CHUNK_SIZE = 500
DEFAULT_QUERY_LIMITS = m.QueryLimits()
_INT_LIST_DEC = msgspec.json.Decoder(list[int])
CHANGE_KINDS: tuple[ct.ChangeKind, ...] = ("added", "modified")
SUB_CNT = """COALESCE((SELECT COUNT(*) FROM quest_subtitles qs
WHERE qs.channel = {a}.channel AND qs.quest_id = q.quest_id), 0) AS subtitle_count"""
_QEX = """EXISTS (SELECT 1 FROM quests q
WHERE q.channel = ? AND q.collection_id = dl.collection_id AND {})"""
_AL = "SELECT 1 FROM activity_links al WHERE al.channel = ? AND al.activity_id = ?"
_ACT_SQL = f"""(q.activity_id = ? OR EXISTS ({_AL} AND al.target_kind = 'quest'
AND al.target_id = CAST(q.quest_id AS TEXT)) OR (q.chapter_id IS NOT NULL
AND EXISTS ({_AL} AND al.target_kind = 'chapter' AND al.target_id = CAST(q.chapter_id AS TEXT))))"""

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _ObjSeq = Sequence[object]
type RowIter = Iterator[tuple[object, ...]]
type HlOut = tuple[list[m.HighlightSpan], list[m.RubyHighlight]]
type _HlFn = Callable[[str, Sequence[RubyAnnotation]], HlOut] | None
type _OptS = str | None
type _OptCh = Channel | None
type _OptI = int | None
type _OptP = tuple[str, str] | None
type _Ids = Collection[int]


class ResolvedTextFilter(msgspec.Struct, frozen=True):
    channel: Channel
    scope: ct.TextScope = "latest"
    as_of_seq: int | None = None
    snapshot_span_ids: tuple[int, ...] = ()
    text_sources: tuple[ct.TextSource, ...] = ()
    first_seen_kind: ct.FirstSeenKind = "value"
    first_seen_min_seq: int | None = None
    first_seen_max_seq: int | None = None
    last_seen_min_seq: int | None = None
    last_seen_max_seq: int | None = None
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


class ServiceBase:
    _db_conn: SqliteConnectionPool
    _has_beta: bool
    _limits: m.QueryLimits

    def _ch(self, ch: Channel) -> Channel:
        return validate_channel(ch, has_beta=self._has_beta)

    def _val_cl(self, ch: Channel, loc: Locale, sec: Locale | None = None) -> Locale | None:
        self._ch(ch)
        validate_locale(loc)
        return validate_secondary_locale(sec, loc)

    def _qd(self, sql: str, ps: _ObjSeq = ()) -> list[_Row]:
        with self._db_conn.acquire() as conn:
            return query_dicts(conn, sql, ps)

    def _qs[T: msgspec.Struct](self, cls: type[T], sql: str, ps: _ObjSeq = ()) -> list[T]:
        with self._db_conn.acquire() as conn:
            return query_structs(conn, cls, sql, ps)


def reject(bad: bool, msg: str) -> None:
    if bad:
        raise ValueError(msg)


def j_ch(tbl: str, a: str, on: str, col: str = "collection_id", left: bool = False) -> str:
    p = "LEFT " if left else ""
    return f"{p}JOIN {tbl} {a} ON {a}.channel = {on}.channel AND {a}.{col} = {on}.{col}"


def j_qc(a: str) -> str:
    return f"{j_ch('quests', 'q', a, left=True)} {j_ch('chapters', 'ch', 'q', 'chapter_id', True)}"


def check_enum[T: str](value: T, allowed: Collection[str], name: str) -> T:
    reject(value not in allowed, f"Unsupported {name} {value!r}; expected one of {allowed}")
    return value


def clean_str(v: _OptS, req: str = "") -> _OptS:
    if v is None:
        return None
    reject(not (s := v.strip()) and bool(req), f"{req} cannot be empty")
    return s or None


def validate_channel(value: Channel, *, has_beta: bool = True) -> Channel:
    ch = check_enum(value, ct.CHANNELS, "channel")
    reject(ch == "BETA" and not has_beta, "Bundle does not contain BETA channel data")
    return ch


def validate_locale(value: Locale) -> Locale:
    return check_enum(value, ct.LOCALES, "locale")


def validate_secondary_locale(value: Locale | None, primary: Locale | None = None) -> Locale | None:
    if value is not None and validate_locale(value) == primary:
        raise ValueError(f"secondary_locale cannot equal locale ({primary!r})")
    return value


def validate_bound(v: _OptI, mx: _OptI, name: str = "limit") -> None:
    reject(v is None and mx is not None, f"{name} cannot be None when max is {mx}")
    if v is not None and (v < 0 or (mx is not None and v > mx)):
        raise ValueError(f"{name} {'must be non-negative' if v < 0 else f'cannot exceed {mx}'}")


def manifest_versions(mn: bm.Manifest, ch: Channel) -> tuple[_OptS, _OptS]:
    if ch == "REL":
        return mn.previous_rel, mn.latest_rel
    return (mn.latest_rel, mn.latest_beta) if mn.latest_rel and mn.latest_beta else (None, None)


def as_int(v: object) -> int:
    return v if isinstance(v, int) else int(str(v))


def opt_int(v: object) -> _OptI:
    return None if v is None else as_int(v)


def decode_int_list(raw: str) -> list[int]:
    return _INT_LIST_DEC.decode(raw) if raw else []


def to_span_ranges(raw: Sequence[tuple[int, int]]) -> list[m.VersionSpanRange]:
    return [m.VersionSpanRange(start_seq=s, end_seq=e) for s, e in raw]


def slice_page[T](items: Sequence[T], offset: int, limit: _OptI) -> list[T]:
    return list(items[offset:] if limit is None else items[offset : offset + limit])


def sql_in(col: str, n: int) -> str:
    return f"{col} = ?" if n == 1 else f"{col} IN ({','.join('?' * n)})"


def scalar_int(conn: _Conn, sql: str, params: _ObjSeq = ()) -> int:
    return as_int(r[0]) if (r := conn.execute(sql, params).fetchone()) is not None else 0


def iter_chunked[T: (int, str)](
    conn: _Conn, sql: str, vs: Sequence[T], pfx: _ObjSeq = (), sfx: _ObjSeq = ()
) -> RowIter:
    xs = list(dict.fromkeys(vs))
    for i in range(0, len(xs), IN_CHUNK_SIZE):
        c = xs[i : i + IN_CHUNK_SIZE]
        q = sql.replace("{ph}", ",".join("?" * len(c)))
        yield from cast("RowIter", conn.execute(q, [*pfx, *c, *sfx]))


def query_dicts(conn: _Conn, sql: str, params: _ObjSeq = ()) -> list[_Row]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur]


def chunked_dicts[T: (int, str)](
    conn: _Conn, sql: str, vs: Sequence[T], pfx: _ObjSeq = (), sfx: _ObjSeq = ()
) -> list[_Row]:
    xs, out = list(dict.fromkeys(vs)), list[_Row]()
    for i in range(0, len(xs), IN_CHUNK_SIZE):
        c = xs[i : i + IN_CHUNK_SIZE]
        out.extend(query_dicts(conn, sql.replace("{ph}", ",".join("?" * len(c))), [*pfx, *c, *sfx]))
    return out


def conv[T: msgspec.Struct](cls: type[T], row: Mapping[str, object]) -> T:
    return msgspec.convert(row, cls, strict=False)


def pack[T: msgspec.Struct](cls: type[T], *vals: object) -> T:
    return conv(cls, dict(zip(cls.__struct_fields__, vals, strict=True)))


def convert_rows[T: msgspec.Struct](cls: type[T], rows: Sequence[Mapping[str, object]]) -> list[T]:
    return [conv(cls, r) for r in rows]


def query_structs[T: msgspec.Struct](
    conn: _Conn, cls: type[T], sql: str, ps: _ObjSeq = ()
) -> list[T]:
    return convert_rows(cls, query_dicts(conn, sql, ps))


def active_cl_sql(a: str, loc: str) -> str:
    n, m_ = f"{a}.new_line_count_{loc}", f"{a}.modified_line_count_{loc}"
    return f"({n} + {m_} + {a}.redacted_line_count) > 0"


def fetch_names(
    conn: _Conn, tbl: str, col: str, ids: _Ids, loc: str, sec: _OptS = None, ch: _OptCh = None
) -> dict[int, tuple[str, _OptS]]:
    if not ids:
        return {}
    sc, cc = (f", name_{sec}" if sec else ""), ("channel = ? AND " if ch else "")
    sql = f"SELECT {col}, name_{loc}{sc} FROM {tbl} WHERE {cc}{col} IN ({{ph}})"
    rows = iter_chunked(conn, sql, sorted(ids), (ch,) if ch else ())
    return {as_int(r[0]): (str(r[1]), str(r[2]) if sec else None) for r in rows}


def fetch_cl_entries(
    conn: _Conn, ch: Channel, loc: Locale, src: int, ks: Sequence[str], extra: str = ""
) -> RowIter:
    sql = f"""SELECT text_key, change_kind, old_doc_id, new_doc_id, diff_json FROM changelog_entries
WHERE channel = ? AND locale = ? AND text_source = ?{extra} AND text_key IN ({{ph}})"""
    return iter_chunked(conn, sql, ks, (ch, bm.LOCALE_TO_CODE[loc], src))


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
    rf: ResolvedTextFilter, channel: _OptCh = None, *, is_sub: bool = False
) -> tuple[list[str], list[int | str]]:
    ch = rf.channel if channel is None else channel
    if is_sub and (rf.speaker_ids is not None or rf.talk_role_id is not None):
        return ["0 = 1"], []
    cls, ps = list[str](), list[int | str]()
    if not is_sub and (sids := rf.speaker_ids) is not None:
        op = sql_in("", len(sids)) if sids else ""
        s_cl = f"(dl.speaker_id{op} OR dl.override_speaker_id{op} OR dl.title_speaker_id{op})"
        cls.append(s_cl if sids else "0 = 1")
        ps.extend((*sids,) * 3)
    if not is_sub and rf.talk_role_id is not None:
        cls.append("dl.talk_role_id = ?")
        ps.append(rf.talk_role_id)
    if rf.collection_id is not None:
        cls.append(f"{'q' if is_sub else 'dl'}.collection_id = ?")
        ps.append(rf.collection_id)
    if (cid := rf.chapter_id) is not None:
        cls.append("q.chapter_id = ?" if is_sub else _QEX.format("q.chapter_id = ?"))
        ps.extend((cid,) if is_sub else (ch, cid))
    if (aid := rf.activity_id) is not None:
        a_p: tuple[int | str, ...] = (aid, ch, aid, ch, aid)
        dl_a = f"(dl.collection_id = 'activity_talk:' || ? OR {_QEX.format(_ACT_SQL)})"
        cls.append(_ACT_SQL if is_sub else dl_a)
        ps.extend(a_p if is_sub else (aid, ch, *a_p))
    if not cls:
        return [], []
    return (
        (["q.channel = ?", *cls], [ch, *ps]) if is_sub else ([f"dl.in_{ch.lower()} = 1", *cls], ps)
    )


def fetch_old_texts(conn: _Conn, doc_ids: Sequence[int]) -> dict[int, tuple[str, str]]:
    if not doc_ids:
        return {}
    sql = "SELECT doc_id, text, ruby_json FROM distinct_texts WHERE doc_id IN ({ph})"
    return {as_int(d): (str(t), str(rj)) for d, t, rj in iter_chunked(conn, sql, doc_ids)}


def build_hit_change(
    kind: object, oid: _OptI, new_t: str, loc: Locale, old: _OptP, dj: str, hl_fn: _HlFn = None
) -> m.HitChange | None:
    if kind == "added":
        return m.AddedChange()
    if kind != "modified" or oid is None:
        return None
    rub = decode_ruby_annotations(old[1]) if old and old[1] else []
    fb = compute_diff_blocks(old[0], new_t, locale=loc) if old else []
    diff = decode_diff_json(dj) if dj else fb
    thl, rhl = hl_fn(old[0], rub) if hl_fn and old else ([], [])
    return pack(m.ModifiedChange, oid, rub, diff, thl, rhl)
