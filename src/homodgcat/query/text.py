from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import NamedTuple

import msgspec
import tantivy

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import tokenize as tok
from homodgcat.core import types as ct
from homodgcat.core.diff import compute_diff_blocks
from homodgcat.core.ruby import RubyAnnotation, decode_ruby_annotations
from homodgcat.core.types import ChangeKind, Channel, Locale, SearchSort, TextSource
from homodgcat.core.version import encode_version
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query import tantivy_query as tq
from homodgcat.query._sql import (
    ResolvedTextFilter,
    as_int,
    conv,
    convert_rows,
    iter_chunked,
    opt_int,
)
from homodgcat.query.dialogue import fetch_refs_for_keys
from homodgcat.query.highlight import compute_highlights

_WS_RE = re.compile(
    r"^[ \t\n\r\x0b\x0c\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$"
)
_REC_COLS = (
    "r.doc_id, r.text_key, r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta"
)
_DIST_COLS = (
    "d.doc_id, d.locale, d.text_source, d.text, d.ruby_json, "
    "d.value_first_seen_code, d.in_latest_rel, d.in_latest_beta"
)
_J_CL = (
    "JOIN text_records r ON r.doc_id = cl.new_doc_id AND r.text_key = cl.text_key "
    "AND r.text_source = cl.text_source AND r.locale = cl.locale"
)
_DESC = frozenset({"relevance", "newest", "alpha_desc", "length_desc"})
_B_PHASES = (
    " AND r.in_latest_beta = 1 AND r.in_latest_rel = 1",
    " AND r.in_latest_beta = 1 AND r.in_latest_rel = 0",
    " AND r.in_latest_beta = 0 AND r.in_latest_rel = 1",
    " AND r.in_latest_beta = 0 AND r.in_latest_rel = 0",
)
_R_PHASES = (" AND r.in_latest_rel = 1", " AND r.in_latest_rel = 0")
_SRC_RANK = (
    "CASE r.text_source "
    + " ".join(f"WHEN {bm.TEXT_SOURCE_TO_CODE[s]} THEN {r}" for s, r in ct.TEXT_SOURCE_RANK.items())
    + f" ELSE {len(ct.TEXT_SOURCE_RANK)} END ASC"
)

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _RF = ResolvedTextFilter
type _Ints = Sequence[int]
type _Strs = Sequence[str]
type _SecK = tuple[TextSource, str]
type _SortOrd = tuple[str | None, tantivy.Order | None]
type _DocCand = tuple[float, int, int]
type _SKey = tuple[float | int, int, int, int]
type _Srch = tantivy.Searcher
type _Q = tantivy.Query
type _SRes = tantivy.SearchResult


class _DistRow(NamedTuple):
    doc_id: int
    locale: Locale
    text_source: TextSource
    text: str
    ruby_json: str
    value_first_seen_code: int
    in_latest_rel: bool
    in_latest_beta: bool


class _ModCand(NamedTuple):
    old_doc_id: int
    new_doc_id: int
    diff_json: str
    key_count: int
    score: float
    sort_key: int


def _pres_sql(ch: Channel, hist: bool) -> str | None:
    if not hist:
        return f"r.in_latest_{ch.lower()} = 1"
    return "r.has_rel = 1" if ch == "REL" else None


def _kord_sql(ch: Channel) -> str:
    return f"r.ref_kind_{ch.lower()} DESC, r.pair_first_seen_code DESC, r.text_key ASC"


def _doc_match(a: str) -> str:
    return (
        f"((r.locale = {bm.LOCALE_CHS} AND {a}.doc_id_chs = r.doc_id) "
        f"OR (r.locale = {bm.LOCALE_EN} AND {a}.doc_id_en = r.doc_id))"
    )


def _skey(sort: SearchSort, sc: float, sk: int, grp: int, did: int, oid: int) -> _SKey:
    return (-sc if sort == "relevance" else (-sk if sort in _DESC else sk), grp, did, oid)


def _check_qtext(txt: str, name: str, blank: bool) -> None:
    if blank:
        raise ValueError(f"{name}.text cannot be blank")
    if len(txt) > tok.MAX_SEARCH_QUERY_CHARS:
        raise ValueError(f"{name}.text cannot exceed {tok.MAX_SEARCH_QUERY_CHARS} characters")


def _val_query(q: m.TextQuery | None, loc: Locale) -> None:
    if q is None:
        return
    if isinstance(q, m.FuzzyQuery):
        sq.check_enum(q.operator, ("and", "or"), "operator")
        _check_qtext(q.text, "FuzzyQuery", not q.text.strip())
        return
    if not isinstance(q, m.ExactQuery):
        raise TypeError(f"query must be FuzzyQuery, ExactQuery, or None, got {type(q).__name__}")
    if q.case_sensitive and loc == "CHS":
        raise ValueError("case_sensitive=True is only supported for locale='EN'")
    leaves = 0

    def _walk(node: m.ExactExpr, d: int) -> None:
        nonlocal leaves
        if d > tok.MAX_EXACT_DEPTH:
            raise ValueError(f"ExactQuery nesting depth cannot exceed {tok.MAX_EXACT_DEPTH}")
        if isinstance(node, m.ExactTerm):
            _check_qtext(node.text, "ExactTerm", _WS_RE.fullmatch(node.text) is not None)
            leaves += 1
            if leaves > tok.MAX_EXACT_TERMS:
                raise ValueError(f"ExactQuery cannot exceed {tok.MAX_EXACT_TERMS} terms")
            return
        if not isinstance(node, (m.ExactAnd, m.ExactOr)):
            raise TypeError(f"Unsupported ExactExpr node: {type(node).__name__}")
        if not node.clauses:
            raise ValueError(f"{type(node).__name__}.clauses cannot be empty")
        for c in node.clauses if isinstance(node, m.ExactOr) else (*node.clauses, *node.exclude):
            _walk(c, d + 1)

    _walk(q.expr, 1)


def _strip_req(v: str | None, name: str) -> str | None:
    if v is None:
        return None
    if not (s := v.strip()):
        raise ValueError(f"{name} cannot be empty")
    return s


def _dedupe_enums[T: str](vals: Sequence[T], allowed: Collection[str], name: str) -> tuple[T, ...]:
    return tuple(dict.fromkeys(sq.check_enum(v, allowed, name) for v in vals))


def _val_filters(
    req: m.TextFilterBase,
    has_beta: bool,
    has_dlg: Callable[[Channel], bool],
    loc: Locale | None = None,
) -> _RF:
    ch = sq.validate_channel(req.channel, has_beta=has_beta)
    sec = sq.validate_secondary_locale(req.secondary_locale, loc)
    srcs = _dedupe_enums(req.text_sources, ct.TEXT_SOURCES, "text_source")
    sq.check_enum(req.first_seen_kind, ("value", "pair"), "first_seen_kind")
    if req.changelog is not None:
        sq.check_enum(req.changelog, ("added", "modified", "all"), "changelog")
        if req.include_history:
            raise ValueError("Cannot combine changelog with include_history=True")
    mn = encode_version(req.first_seen_min) if req.first_seen_min is not None else None
    mx = encode_version(req.first_seen_max) if req.first_seen_max is not None else None
    if mn is not None and mx is not None and mn > mx:
        raise ValueError("first_seen_min cannot be greater than first_seen_max")
    rks = _dedupe_enums(req.ref_kinds, ("excel", "dialogue", "none"), "ref_kind")
    spk = _strip_req(req.speaker_name, "speaker_name")
    conts = (req.collection_id, req.chapter_id, req.activity_id)
    dlg_f = any(v is not None for v in (spk, req.talk_role_id, *conts))
    xfn = ct.normalize_excel_name(req.excel_filename) if req.excel_filename is not None else None
    if (dlg_f or "dialogue" in rks) and not has_dlg(ch):
        raise ValueError(f"Dialogue filters are not available on the {ch} channel")
    if req.excel_filename is not None and not xfn:
        raise ValueError("excel_filename cannot be empty")
    if xfn is not None and dlg_f:
        raise ValueError("Cannot combine excel_filename with dialogue filters")
    if xfn is not None and rks and set(rks) != {"excel"}:
        raise ValueError("excel_filename can only be combined with ref_kinds=['excel']")
    if dlg_f and rks and set(rks) != {"dialogue"}:
        raise ValueError("Dialogue sub-filters can only be combined with ref_kinds=['dialogue']")
    if spk is not None and req.talk_role_id is not None:
        raise ValueError("Cannot specify both speaker_name and talk_role_id")
    if sum(v is not None for v in conts) > 1:
        raise ValueError(
            "Cannot specify more than one of collection_id, chapter_id, and activity_id"
        )
    trid, cid = (
        _strip_req(req.talk_role_id, "talk_role_id"),
        _strip_req(req.collection_id, "collection_id"),
    )
    return ResolvedTextFilter(
        req.channel,
        req.include_history,
        srcs,
        req.first_seen_kind,
        mn,
        mx,
        rks,
        xfn,
        spk,
        trid,
        cid,
        req.chapter_id,
        req.activity_id,
        sec,
    )


def _needs_overfetch(rf: _RF, is_cl: bool) -> bool:
    spk = rf.speaker_ids is not None or rf.talk_role_id is not None
    cont = any(v is not None for v in (rf.collection_id, rf.chapter_id, rf.activity_id))
    pair = rf.first_seen_kind == "pair" and (
        rf.first_seen_min_code is not None or rf.first_seen_max_code is not None
    )
    extra = spk or cont or rf.excel_filename is not None or bool(rf.ref_kinds)
    return (pair or extra) if is_cl else ((spk and cont) or (pair and extra))


def _cl_where(
    ch: Channel, kind: ChangeKind | None, oid: int | None, loc: Locale | None = None
) -> tuple[list[str], list[int | str]]:
    cs = ["cl.channel = ?", "cl.locale = ?" if loc else "cl.locale = r.locale"]
    ps: list[int | str] = [ch] if loc is None else [ch, bm.LOCALE_TO_CODE[loc]]
    cs.append("cl.change_kind = ?" if kind else "cl.change_kind IN ('added', 'modified')")
    if kind is not None:
        ps.append(kind)
    if oid is not None:
        cs.append("cl.old_doc_id = ?")
        ps.append(oid)
    return cs, ps


def _rec_filter_sql(rf: _RF, include_cl: bool = True) -> tuple[str, list[int | str]]:
    cls, ps = list[str](), list[int | str]()
    if (pres := _pres_sql(rf.channel, rf.include_history)) is not None:
        cls.append(pres)
    if rf.first_seen_kind == "pair":
        for op, c in ((">=", rf.first_seen_min_code), ("<=", rf.first_seen_max_code)):
            if c is not None:
                cls.append(f"r.pair_first_seen_code {op} ?")
                ps.append(c)
    cs = rf.channel.lower()
    rcol = f"r.ref_kind_{cs}"
    if rf.ref_kinds:
        cds = [bm.REF_KIND_TO_CODE[rk] for rk in rf.ref_kinds]
        cls.append(sq.sql_in(rcol, len(cds)))
        ps.extend(cds)
    if rf.excel_filename is not None:
        cls.append(
            f"{rcol} = {bm.REF_KIND_EXCEL} AND EXISTS (SELECT 1 FROM text_excel_refs er "
            f"JOIN excel_files ef ON ef.file_id = er.file_id WHERE er.text_key = r.text_key "
            f"AND ef.filename = ? AND er.in_{cs} = 1)"
        )
        ps.append(rf.excel_filename)
    lcl, lp = sq.ref_filter_sql(rf, rf.channel)
    if lcl:
        lex = (
            f"({rcol} = {bm.REF_KIND_DIALOGUE} AND EXISTS (SELECT 1 FROM dialogue_lines dl "
            f"WHERE dl.text_key = r.text_key AND {_doc_match('dl')} AND {' AND '.join(lcl)}))"
        )
        no_spk = rf.speaker_ids is None and rf.talk_role_id is None and not rf.ref_kinds
        if no_spk and (not rf.text_sources or "Subtitle" in rf.text_sources):
            scl, sp = sq.ref_filter_sql(rf, rf.channel, is_sub=True)
            sex = (
                f"(r.text_source = {bm.TEXT_SOURCE_SUBTITLE} AND EXISTS ("
                "SELECT 1 FROM quest_subtitles qs JOIN quests q ON q.channel = qs.channel "
                "AND q.quest_id = qs.quest_id WHERE qs.channel = ? "
                f"AND qs.subtitle_key = r.text_key AND {_doc_match('qs')} AND {' AND '.join(scl)}))"
            )
            cls.append(f"({lex} OR {sex})")
            ps.extend((*lp, rf.channel, *sp))
        else:
            cls.append(lex)
            ps.extend(lp)
    if include_cl and rf.changelog_channel is not None:
        cc, cp = _cl_where(rf.changelog_channel, rf.changelog_kind, rf.changelog_old_doc_id)
        cc.extend(
            (
                "cl.new_doc_id = r.doc_id",
                "cl.text_key = r.text_key",
                "cl.text_source = r.text_source",
            )
        )
        cls.append(f"EXISTS (SELECT 1 FROM changelog_entries cl WHERE {' AND '.join(cc)})")
        ps.extend(cp)
    return (" AND " + " AND ".join(cls)) if cls else "", ps


def _rd_titles(
    conn: _Conn, keys: _Strs, loc: Locale, ch: Channel, hist: bool = False
) -> dict[str, str]:
    if not keys:
        return {}
    is_b = ch == "BETA"
    te = "COALESCE(title_beta, title_rel)" if is_b else "title_rel"
    cond = ("(in_beta = 1 OR in_rel = 1)" if hist else "in_beta = 1") if is_b else "in_rel = 1"
    sql = (
        f"SELECT text_key, {te} FROM readable_titles "
        f"WHERE locale = ? AND text_key IN ({{ph}}) AND {cond}"
    )
    lc = (bm.LOCALE_TO_CODE[loc],)
    return {str(k): str(t) for k, t in iter_chunked(conn, sql, keys, lc) if t is not None}


def _tv(
    s: _Srch, q: _Q, lim: int, off: int, ord_: _SortOrd = (None, None), cnt: bool = True
) -> _SRes:
    if ord_[0] is not None and ord_[1] is not None:
        return s.search(q, limit=lim, count=cnt, order_by_field=ord_[0], offset=off, order=ord_[1])
    return s.search(q, limit=lim, count=cnt, offset=off)


def _ext_hits(s: _Srch, res: _SRes) -> list[tuple[float | int, int]]:
    if not res.hits:
        return []
    dids = s.fast_field_values("doc_id", [a for _, a in res.hits])
    return [(sc, int(d)) for (sc, _), d in zip(res.hits, dids, strict=True) if d is not None]


def _all_hits(
    s: _Srch, q: _Q, ord_: _SortOrd = (None, None), init: int = 50_000
) -> list[tuple[float | int, int]]:
    res = _tv(s, q, init, 0, ord_)
    if (tot := int(getattr(res, "count", None) or 0)) == 0:
        return []
    return _ext_hits(s, _tv(s, q, tot, 0, ord_, False) if tot > init else res)


class TextService:
    def __init__(
        self,
        db_conn: SqliteConnectionPool,
        indexes: Mapping[Locale, tantivy.Index],
        has_beta: bool,
        limits: m.QueryLimits = sq.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._db_conn, self._indexes, self._has_beta = db_conn, indexes, has_beta
        self._limits = limits
        self._vlabels, self._vspans = db_conn.version_labels, db_conn.version_spans

    def _idx(self, loc: Locale) -> tantivy.Index:
        if (idx := self._indexes.get(loc)) is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed BundleSearcher")
        return idx

    def _val_cl(self, ch: Channel, loc: Locale, sec: Locale | None) -> Locale | None:
        sq.validate_channel(ch, has_beta=self._has_beta)
        sq.validate_locale(loc)
        return sq.validate_secondary_locale(sec, loc)

    def _vlabel(self, c: int) -> str:
        return self._vlabels.get(c, str(c))

    def _vspan(self, sid: int, ch: Channel) -> str:
        return "" if (p := self._vspans.get(sid)) is None else p[0 if ch == "REL" else 1]

    def _resolve_spk(self, rf: _RF, loc: Locale, conn: _Conn | None = None) -> _RF:
        if rf.speaker_name is None:
            return rf
        if not (norm := tok.normalize_for_search(rf.speaker_name).strip()):
            return msgspec.structs.replace(rf, speaker_ids=())
        sql = (
            f"SELECT speaker_id FROM speakers WHERE in_{rf.channel.lower()} = 1 "
            f"AND name_{loc.lower()}_norm = ? ORDER BY speaker_id ASC"
        )
        if conn is not None:
            sids = tuple(as_int(r[0]) for r in conn.execute(sql, (norm,)))
        else:
            with self._db_conn.acquire() as c:
                sids = tuple(as_int(r[0]) for r in c.execute(sql, (norm,)))
        return msgspec.structs.replace(rf, speaker_ids=sids)

    def _dmap(self, conn: _Conn, dids: _Ints) -> dict[int, _DistRow]:
        if not dids:
            return {}
        sql = f"SELECT {_DIST_COLS} FROM distinct_texts d WHERE d.doc_id IN ({{ph}})"
        out: dict[int, _DistRow] = {}
        for d, lo, ts, t, rj, fs, rel, beta in iter_chunked(conn, sql, dids):
            di = as_int(d)
            l_, s_ = bm.CODE_TO_LOCALE[as_int(lo)], bm.CODE_TO_TEXT_SOURCE[as_int(ts)]
            out[di] = _DistRow(di, l_, s_, str(t), str(rj), as_int(fs), bool(rel), bool(beta))
        return out

    def _count_docs(
        self, dids: _Ints, rf: _RF, loc: Locale | None = None, conn: _Conn | None = None
    ) -> dict[int, int]:
        if not dids:
            return {}
        uids = sorted(set(dids))

        def _run(c: _Conn) -> dict[int, int]:
            if rf.changelog_channel and loc and len(uids) > sq.IN_CHUNK_SIZE:
                rw, rp = _rec_filter_sql(rf, False)
                cc, cp = _cl_where(
                    rf.changelog_channel, rf.changelog_kind, rf.changelog_old_doc_id, loc
                )
                sql = (
                    f"SELECT cl.new_doc_id, COUNT(*) FROM changelog_entries cl {_J_CL} "
                    f"WHERE {' AND '.join(cc)}{rw} GROUP BY cl.new_doc_id"
                )
                allow = set(uids)
                return {
                    d: as_int(n)
                    for rd, n in c.execute(sql, [*cp, *rp])
                    if (d := as_int(rd)) in allow
                }
            ew, fp = _rec_filter_sql(rf)
            sql = (
                "SELECT r.doc_id, COUNT(*) FROM text_records r "
                f"WHERE r.doc_id IN ({{ph}}){ew} GROUP BY r.doc_id"
            )
            return {as_int(d): as_int(n) for d, n in iter_chunked(c, sql, uids, sfx=fp)}

        if conn is not None:
            return _run(conn)
        with self._db_conn.acquire() as c:
            return _run(c)

    def _fetch_pages(
        self, conn: _Conn, dids: _Ints, rf: _RF, lim: int | None, off: int = 0
    ) -> dict[int, list[_Row]]:
        uids = list(dict.fromkeys(dids))
        if not uids or lim == 0:
            return {d: [] for d in uids}
        ew, fp = _rec_filter_sql(rf)
        ord_s = _kord_sql(rf.channel)
        phs = (
            ("",) if not rf.include_history else (_B_PHASES if rf.channel == "BETA" else _R_PHASES)
        )
        out: dict[int, list[_Row]] = {}
        for d in uids:
            acc, rl, ro = list[_Row](), lim, off
            for ph in phs:
                if rl is not None and rl <= 0:
                    break
                w = f"r.doc_id = ?{ph}{ew}"
                if ro > 0 and len(phs) > 1:
                    cnt = sq.scalar_int(
                        conn, f"SELECT COUNT(*) FROM text_records r WHERE {w}", [d, *fp]
                    )
                    if cnt <= ro:
                        ro -= cnt
                        continue
                sql = (
                    f"SELECT {_REC_COLS} FROM text_records r "
                    f"WHERE {w} ORDER BY {ord_s} LIMIT ? OFFSET ?"
                )
                rows = sq.query_dicts(conn, sql, [d, *fp, -1 if rl is None else rl, ro])
                acc.extend(rows)
                ro, rl = 0, (None if rl is None else rl - len(rows))
            out[d] = acc
        return out

    def _hyd_sec(
        self, conn: _Conn, pairs: Sequence[_SecK], sec: Locale, ch: Channel, cl_ch: Channel | None
    ) -> dict[_SecK, m.SecondaryText]:
        if not pairs:
            return {}
        by_s: dict[TextSource, list[str]] = defaultdict(list)
        for s, k in dict.fromkeys(pairs):
            by_s[s].append(k)
        sc = bm.LOCALE_TO_CODE[sec]
        sql = (
            "SELECT r.text_key, d.doc_id, d.text, d.ruby_json, r.span_id, r.pair_first_seen_code "
            "FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id "
            "WHERE r.text_source = ? AND r.text_key IN ({ph}) AND r.locale = ? "
            f"AND r.in_latest_{ch.lower()} = 1"
        )
        srows, found = dict[_SecK, _Row](), defaultdict[TextSource, list[str]](list)
        for s, ks in by_s.items():
            for r in sq.chunked_dicts(conn, sql, ks, (bm.TEXT_SOURCE_TO_CODE[s],), (sc,)):
                tk = str(r["text_key"])
                srows[(s, tk)] = r
                found[s].append(tk)
        stits = _rd_titles(conn, found.get("Readable", ()), sec, ch)
        scl, oids = dict[_SecK, _Row](), list[int]()
        if cl_ch and srows:
            csql = (
                "SELECT text_key, change_kind, old_doc_id, diff_json FROM changelog_entries "
                "WHERE channel = ? AND locale = ? AND text_source = ? AND text_key IN ({ph})"
            )
            for s, ks in found.items():
                for cr in sq.chunked_dicts(conn, csql, ks, (cl_ch, sc, bm.TEXT_SOURCE_TO_CODE[s])):
                    scl[(s, str(cr["text_key"]))] = cr
                    if cr["change_kind"] == "modified" and cr["old_doc_id"] is not None:
                        oids.append(as_int(cr["old_doc_id"]))
        ots = sq.fetch_old_texts(conn, oids)
        out: dict[_SecK, m.SecondaryText] = {}
        for pk, r in srows.items():
            chg: m.HitChange | None = None
            if cr := scl.get(pk):
                oid = opt_int(cr["old_doc_id"])
                old_p = ots.get(oid) if oid is not None else None
                chg = sq.build_hit_change(
                    cr["change_kind"], oid, str(r["text"]), sec, old_p, str(cr["diff_json"])
                )
            r["rubies"] = decode_ruby_annotations(str(r["ruby_json"]))
            r["version_spans"] = self._vspan(as_int(r["span_id"]), ch)
            r["pair_first_seen"] = self._vlabel(as_int(r["pair_first_seen_code"]))
            r["readable_title"], r["change"] = (
                (stits.get(pk[1]) if pk[0] == "Readable" else None),
                chg,
            )
            out[pk] = conv(m.SecondaryText, r)
        return out

    def _hyd_keys[K](
        self,
        conn: _Conn,
        items: Sequence[tuple[K, int]],
        dm: Mapping[int, _DistRow],
        recs_by: Mapping[K, list[_Row]],
        loc: Locale,
        rf: _RF,
    ) -> dict[K, list[m.HydratedKey]]:
        ic, allow_d = (
            ("in_latest_beta" if rf.channel == "BETA" else "in_latest_rel"),
            self._db_conn.has_dialogue(rf.channel),
        )
        rdk, xlk, secp = list[str](), list[str](), list[_SecK]()
        ddocs, sdocs = dict[str, int](), dict[str, int]()
        for ik, did in items:
            if (dist := dm.get(did)) is None:
                continue
            src = dist.text_source
            for r in recs_by.get(ik, ()):
                tk, inc = str(r["text_key"]), bool(r[ic])
                if src == "Readable":
                    rdk.append(tk)
                elif src == "TextMap" and inc:
                    xlk.append(tk)
                    if allow_d:
                        ddocs[tk] = as_int(r["doc_id"])
                elif src == "Subtitle" and allow_d and inc:
                    sdocs[tk] = as_int(r["doc_id"])
                if rf.secondary_locale and inc:
                    secp.append((src, tk))
        rdt = _rd_titles(conn, rdk, loc, rf.channel, rf.include_history)
        xlr: dict[str, list[m.ExcelRef]] = defaultdict(list)
        if xlk:
            cs = rf.channel.lower()
            xsql = (
                f"SELECT er.text_key, ef.filename, er.first_line_{cs} AS first_line, "
                f"MAX(1, er.match_count_{cs}) AS match_count FROM text_excel_refs er "
                f"JOIN excel_files ef ON ef.file_id = er.file_id WHERE er.text_key IN ({{ph}}) "
                f"AND er.in_{cs} = 1 ORDER BY er.text_key ASC, ef.filename ASC"
            )
            for row in sq.chunked_dicts(conn, xsql, xlk):
                xlr[str(row["text_key"])].append(conv(m.ExcelRef, row))
        secm = (
            self._hyd_sec(conn, secp, rf.secondary_locale, rf.channel, rf.changelog_channel)
            if secp and rf.secondary_locale
            else {}
        )
        drefs = fetch_refs_for_keys(conn, self._db_conn, False, list(ddocs), rf, loc, ddocs)
        srefs = fetch_refs_for_keys(conn, self._db_conn, True, list(sdocs), rf, loc, sdocs)
        out: dict[K, list[m.HydratedKey]] = {}
        for ik, did in items:
            if (dist := dm.get(did)) is None:
                continue
            src, is_tm, rs = dist.text_source, dist.text_source == "TextMap", recs_by.get(ik, ())
            for r in rs:
                inc, tk = bool(r[ic]), str(r["text_key"])
                ref_m = drefs if is_tm else (srefs if src == "Subtitle" else None)
                r["pair_first_seen"] = self._vlabel(as_int(r["pair_first_seen_code"]))
                r["version_spans"] = self._vspan(as_int(r["span_id"]), rf.channel)
                r["readable_title"] = rdt.get(tk) if src == "Readable" else None
                r["excel_refs"] = [*xlr[tk]] if is_tm and inc else []
                r["secondary"] = secm.get((src, tk)) if rf.secondary_locale and inc else None
                r["dialogue_refs"] = [*ref_m.get(tk, ())] if allow_d and inc and ref_m else []
            out[ik] = convert_rows(m.HydratedKey, rs)
        return out

    def _make_hit(
        self,
        dist: _DistRow,
        sc: float,
        kcnt: int,
        keys: list[m.HydratedKey],
        q: m.TextQuery | None,
        loc: Locale,
        chg: m.HitChange | None = None,
    ) -> m.SearchHit:
        rub = decode_ruby_annotations(dist.ruby_json)
        thl, rhl = compute_highlights(dist.text, rub, q, locale=loc)
        return m.SearchHit(
            doc_id=dist.doc_id,
            locale=dist.locale,
            text_source=dist.text_source,
            text=dist.text,
            rubies=rub,
            score=sc,
            value_first_seen=self._vlabel(dist.value_first_seen_code),
            in_latest_rel=dist.in_latest_rel,
            in_latest_beta=dist.in_latest_beta,
            total_key_count=kcnt,
            keys=keys,
            text_highlights=thl,
            ruby_highlights=rhl,
            change=chg,
        )

    def _hyd_docs(
        self,
        cands: Sequence[_DocCand],
        cnts: Mapping[int, int],
        req: m.SearchRequest,
        rf: _RF,
        chg: m.HitChange | None = None,
    ) -> list[m.SearchHit]:
        if not cands:
            return []
        dids = [d for _, _, d in cands]
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, dids)
            pgs = self._fetch_pages(conn, dids, rf, req.key_limit)
            hyd = self._hyd_keys(conn, [(d, d) for d in dids], dm, pgs, req.locale, rf)
        return [
            self._make_hit(dist, sc, cnts.get(d, 0), hyd.get(d, []), req.query, req.locale, chg)
            for sc, _, d in cands
            if (dist := dm.get(d)) is not None
        ]

    def _hyd_mods(
        self, grps: Sequence[_ModCand], req: m.SearchRequest, rf: _RF
    ) -> list[m.SearchHit]:
        if not grps:
            return []
        nhf = msgspec.structs.replace(
            rf, include_history=False, changelog_channel=rf.channel, changelog_kind="modified"
        )
        rw, rp = _rec_filter_sql(nhf, False)
        sql = (
            f"SELECT {_REC_COLS} FROM changelog_entries cl {_J_CL} "
            "WHERE cl.channel = ? AND cl.locale = ? AND cl.change_kind = 'modified' "
            f"AND cl.new_doc_id = ? AND cl.old_doc_id = ?{rw} "
            f"ORDER BY {_kord_sql(rf.channel)} LIMIT ?"
        )
        klim, lc = (-1 if req.key_limit is None else req.key_limit), bm.LOCALE_TO_CODE[req.locale]
        pairs = list(dict.fromkeys((g.old_doc_id, g.new_doc_id) for g in grps))
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, [d for g in grps for d in (g.new_doc_id, g.old_doc_id)])
            pgs: dict[tuple[int, int], list[_Row]] = {}
            for o, n in pairs:
                pgs[(o, n)] = (
                    []
                    if req.key_limit == 0
                    else sq.query_dicts(conn, sql, [rf.channel, lc, n, o, *rp, klim])
                )
            its = [((g.old_doc_id, g.new_doc_id), g.new_doc_id) for g in grps]
            hyd = self._hyd_keys(conn, its, dm, pgs, req.locale, nhf)

        def _hl(t: str, rb: Sequence[RubyAnnotation]) -> sq._HlOut:
            return compute_highlights(t, rb, req.query, locale=req.locale)

        hits: list[m.SearchHit] = []
        for g in grps:
            if (nd := dm.get(g.new_doc_id)) is None:
                continue
            od = dm.get(g.old_doc_id)
            old_p = (od.text, od.ruby_json) if od else None
            chg = sq.build_hit_change(
                "modified", g.old_doc_id, nd.text, req.locale, old_p, g.diff_json, _hl
            )
            ks = hyd.get((g.old_doc_id, g.new_doc_id), [])
            hits.append(self._make_hit(nd, g.score, g.key_count, ks, req.query, req.locale, chg))
        return hits

    def _search_docs(
        self, req: m.SearchRequest, rf: _RF, sort: SearchSort, lim: int | None, off: int
    ) -> tuple[int, list[_DocCand], dict[int, int]]:
        idx = self._idx(req.locale)
        srch, ord_, is_r = idx.searcher(), tq.SORT_SPECS[sort], sort == "relevance"
        stok = (
            f"{rf.changelog_channel.lower()}:{rf.changelog_kind}"
            if rf.changelog_channel and rf.changelog_kind
            else None
        )
        qobj = tq.build_search_query(
            idx, req.query, rf, locale=req.locale, changelog_scope_token=stok
        )
        if not _needs_overfetch(rf, rf.changelog_channel is not None):
            unb = lim == 0 or lim is None
            res = _tv(srch, qobj, 1 if unb else lim, 0 if unb else off, ord_)
            tot = int(getattr(res, "count", None) or 0)
            if unb:
                if lim == 0 or tot == 0 or off >= tot:
                    return tot, [], {}
                if not (off == 0 and tot == 1 and res.hits):
                    res = _tv(srch, qobj, tot - off, off, ord_, False)
            if not (raw := _ext_hits(srch, res)):
                return tot, [], {}
            cands = [(float(v), 0, d) if is_r else (0.0, int(v), d) for v, d in raw]
            cnts = self._count_docs([d for _, _, d in cands], rf, req.locale)
            pg = [c for c in cands if c[2] in cnts]
            return tot, pg[:lim] if lim is not None else pg, cnts
        if not (raw := _all_hits(srch, qobj, (None, None) if lim == 0 else ord_, 1)):
            return 0, [], {}
        cnts = self._count_docs([d for _, d in raw], rf, req.locale)
        if lim == 0:
            return len(cnts), [], {}
        val = [(float(v), 0, d) if is_r else (0.0, int(v), d) for v, d in raw if d in cnts]
        pg = sq.slice_page(val, off, lim)
        return len(val), pg, {d: cnts[d] for _, _, d in pg}

    def _collect_mod(self, req: m.SearchRequest, rf: _RF, sort: SearchSort) -> list[_ModCand]:
        idx = self._idx(req.locale)
        srch, ord_ = idx.searcher(), tq.SORT_SPECS[sort]
        nsc, osc = dict[int, float](), dict[int, float]()
        if req.query is not None:
            tk_ = f"{rf.channel.lower()}:modified"
            nq = tq.build_search_query(
                idx, req.query, rf, locale=req.locale, changelog_scope_token=tk_
            )
            oq = tq.build_old_changelog_query(idx, req.query, rf, locale=req.locale)
            nsc = {d: float(s) for s, d in _all_hits(srch, nq)}
            osc = {d: float(s) for s, d in _all_hits(srch, oq)}
            if not nsc and not osc:
                return []
        rw, rp = _rec_filter_sql(msgspec.structs.replace(rf, include_history=False), False)
        cls = [
            "cl.channel = ? AND cl.locale = ?",
            "cl.change_kind = 'modified' AND cl.old_doc_id IS NOT NULL",
        ]
        ps: list[int | str] = [rf.channel, bm.LOCALE_TO_CODE[req.locale]]
        if 1 <= len(rf.text_sources) < 3:
            cls.append(sq.sql_in("d.text_source", len(rf.text_sources)))
            ps.extend(bm.TEXT_SOURCE_TO_CODE[s] for s in rf.text_sources)
        if rf.first_seen_kind == "value":
            for op, c in ((">=", rf.first_seen_min_code), ("<=", rf.first_seen_max_code)):
                if c is not None:
                    cls.append(f"d.value_first_seen_code {op} ?")
                    ps.append(c)
        py_f = False
        if req.query is not None:
            nids, oids = sorted(nsc), sorted(osc)
            if len(nids) + len(oids) <= 400:
                pairs_ = (("new_doc_id", nids), ("old_doc_id", oids))
                ors = [sq.sql_in(f"cl.{c}", len(xs)) for c, xs in pairs_ if xs]
                ps.extend((*nids, *oids))
                cls.append(f"({' OR '.join(ors)})")
            else:
                py_f = True
        sql = (
            "SELECT cl.old_doc_id, cl.new_doc_id, MIN(cl.diff_json), COUNT(*) "
            f"FROM changelog_entries cl JOIN distinct_texts d ON d.doc_id = cl.new_doc_id {_J_CL} "
            f"WHERE {' AND '.join(cls)}{rw} GROUP BY cl.old_doc_id, cl.new_doc_id"
        )
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, [*ps, *rp]).fetchall()
        grps = [
            (o, n, str(dj), as_int(c))
            for ro, rn, dj, c in rows
            for o, n in ((as_int(ro), as_int(rn)),)
            if not py_f or n in nsc or o in osc
        ]
        if not grps:
            return []
        sks: dict[int, int] = {}
        if ord_[0] is not None and ord_[1] is not None:
            mq = tq.build_changelog_scope_query(idx.schema, channel=rf.channel, scope="modified")
            sks = {d: int(k) for k, d in _all_hits(srch, mq, ord_, max(len(grps) + 64, 2_048))}
        is_r = sort == "relevance"
        cands = [
            _ModCand(
                o, n, dj, c, max(nsc.get(n, 0.0), osc.get(o, 0.0)) if is_r else 0.0, sks.get(n, 0)
            )
            for o, n, dj, c in grps
        ]
        cands.sort(key=lambda c: _skey(sort, c.score, c.sort_key, 0, c.new_doc_id, c.old_doc_id))
        return cands

    def _sr(
        self,
        loc: Locale,
        sec: Locale | None,
        ch: Channel,
        hist: bool,
        sort: SearchSort = "newest",
        req: m.SearchRequest | None = None,
        hits: list[m.SearchHit] | None = None,
    ) -> m.SearchResponse:
        hs = hits or []
        return m.SearchResponse(
            query=req.query if req else None,
            locale=loc,
            secondary_locale=sec,
            channel=ch,
            include_history=hist,
            changelog=req.changelog if req else None,
            sort=sort,
            limit=req.limit if req else None,
            offset=req.offset if req else 0,
            key_limit=req.key_limit if req else 1,
            total=len(hs),
            hits=hs,
        )

    def search(self, request: m.SearchRequest) -> m.SearchResponse:
        req = request
        sq.validate_locale(req.locale)
        sq.validate_bound(req.limit, self._limits.max_search_limit)
        sq.validate_bound(req.offset, self._limits.max_search_offset, "offset")
        sq.validate_bound(req.key_limit, self._limits.max_search_key_limit, "key_limit")
        _val_query(req.query, req.locale)
        rf = _val_filters(req, self._has_beta, self._db_conn.has_dialogue, req.locale)
        empty_q = req.query is None
        if req.sort is not None:
            sq.check_enum(req.sort, tq.SORT_SPECS, "sort")
        if req.sort == "relevance" and empty_q:
            raise ValueError("sort='relevance' requires a non-empty query")
        self._idx(req.locale)
        sort: SearchSort = ("newest" if empty_q else "relevance") if req.sort is None else req.sort
        base = self._sr(
            req.locale, rf.secondary_locale, req.channel, req.include_history, sort, req
        )
        if (rf := self._resolve_spk(rf, req.locale)).speaker_ids == ():
            return base
        arf = msgspec.structs.replace(rf, changelog_channel=req.channel, changelog_kind="added")
        if req.changelog in (None, "added"):
            act = arf if req.changelog == "added" else rf
            tot, cands, cnts = self._search_docs(req, act, sort, req.limit, req.offset)
            chg = m.AddedChange() if req.changelog == "added" else None
            hs = self._hyd_docs(cands, cnts, req, act, chg)
            return msgspec.structs.replace(base, total=tot, hits=hs)
        mods = self._collect_mod(req, rf, sort)
        if req.changelog == "modified":
            msl = sq.slice_page(mods, req.offset, req.limit)
            return msgspec.structs.replace(base, total=len(mods), hits=self._hyd_mods(msl, req, rf))
        mtot = len(mods)
        if empty_q:
            msl = sq.slice_page(mods, req.offset, req.limit) if req.offset < mtot else []
            alim = None if req.limit is None else max(0, req.limit - len(msl))
            atot, ac, acn = self._search_docs(req, arf, sort, alim, max(0, req.offset - mtot))
            hs = [
                *self._hyd_mods(msl, req, rf),
                *self._hyd_docs(ac, acn, req, arf, m.AddedChange()),
            ]
            return msgspec.structs.replace(base, total=mtot + atot, hits=hs)
        needed = None if req.limit is None else (req.offset + req.limit if req.limit else 0)
        atot, ac, acn = self._search_docs(req, arf, sort, needed, 0)
        total = mtot + atot
        if req.limit == 0 or total == 0:
            return msgspec.structs.replace(base, total=total)
        merged: list[tuple[_SKey, _ModCand | _DocCand]] = [
            *((_skey(sort, c.score, c.sort_key, 0, c.new_doc_id, c.old_doc_id), c) for c in mods),
            *((_skey(sort, s, k, 1, d, 0), (s, k, d)) for s, k, d in ac),
        ]
        merged.sort(key=lambda x: x[0])
        ents = [e for _, e in sq.slice_page(merged, req.offset, req.limit)]
        mh = self._hyd_mods([e for e in ents if isinstance(e, _ModCand)], req, rf)
        ac_pg = [e for e in ents if not isinstance(e, _ModCand)]
        ah = self._hyd_docs(ac_pg, acn, req, arf, m.AddedChange())
        by_k: dict[object, m.SearchHit] = {h.doc_id: h for h in ah}
        for h in mh:
            if isinstance(h.change, m.ModifiedChange):
                by_k[(h.doc_id, h.change.old_doc_id)] = h
        ks_ = ((e.new_doc_id, e.old_doc_id) if isinstance(e, _ModCand) else e[2] for e in ents)
        return msgspec.structs.replace(
            base, total=total, hits=[h for k in ks_ if (h := by_k.get(k))]
        )

    def doc_keys(self, request: m.DocKeysRequest) -> m.DocKeysResponse:
        req = request
        if req.locale is not None:
            sq.validate_locale(req.locale)
        sq.validate_bound(req.limit, self._limits.max_doc_keys_limit)
        sq.validate_bound(req.offset, self._limits.max_doc_keys_offset, "offset")
        rf = _val_filters(req, self._has_beta, self._db_conn.has_dialogue, req.locale)
        if req.change_kind is not None:
            sq.check_enum(req.change_kind, sq.CHANGE_KINDS, "change_kind")
            if req.changelog is None:
                raise ValueError("change_kind requires changelog to be set")
            if req.changelog in ("added", "modified") and req.change_kind != req.changelog:
                raise ValueError(
                    f"change_kind={req.change_kind!r} conflicts with changelog={req.changelog!r}"
                )
        if req.old_doc_id is not None:
            if req.changelog not in ("modified", "all"):
                raise ValueError("old_doc_id requires changelog='modified' or 'all'")
            if req.change_kind == "added":
                raise ValueError("Cannot combine old_doc_id with change_kind='added'")
        did = req.doc_id
        empty = m.DocKeysResponse(
            doc_id=did,
            secondary_locale=rf.secondary_locale,
            limit=req.limit,
            offset=req.offset,
            total=0,
            keys=[],
        )
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, [did])
            if (dist := dm.get(did)) is None:
                return empty
            if req.locale is None:
                sq.validate_secondary_locale(rf.secondary_locale, dist.locale)
            v_fs = dist.value_first_seen_code
            fs_bad = rf.first_seen_kind == "value" and (
                (rf.first_seen_min_code is not None and v_fs < rf.first_seen_min_code)
                or (rf.first_seen_max_code is not None and v_fs > rf.first_seen_max_code)
            )
            if (
                (req.locale and req.locale != dist.locale)
                or (rf.text_sources and dist.text_source not in rf.text_sources)
                or fs_bad
            ):
                return empty
            if (rf := self._resolve_spk(rf, dist.locale, conn)).speaker_ids == ():
                return empty
            if req.changelog is not None:
                ck: ChangeKind | None = (
                    "modified"
                    if req.old_doc_id is not None
                    else req.change_kind or (None if req.changelog == "all" else req.changelog)
                )
                rf = msgspec.structs.replace(
                    rf,
                    changelog_channel=req.channel,
                    changelog_kind=ck,
                    changelog_old_doc_id=req.old_doc_id,
                )
            if did not in (tots := self._count_docs([did], rf, conn=conn)):
                return empty
            pgs = self._fetch_pages(conn, [did], rf, req.limit, req.offset)
            hyd = self._hyd_keys(conn, [(did, did)], dm, pgs, dist.locale, rf)
        return msgspec.structs.replace(empty, total=tots[did], keys=hyd.get(did, []))

    def _hist(
        self, conn: _Conn, loc: Locale, src: TextSource, tk: str, ch: Channel
    ) -> list[m.KeyHistoryEntry]:
        cs = " AND r.has_rel = 1" if ch == "REL" else ""
        sql = (
            "SELECT d.doc_id, d.text, d.ruby_json, d.value_first_seen_code, "
            "r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta "
            "FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id "
            f"WHERE r.text_source = ? AND r.text_key = ? AND r.locale = ?{cs} "
            "ORDER BY r.pair_first_seen_code ASC, r.doc_id ASC"
        )
        rows = sq.query_dicts(conn, sql, (bm.TEXT_SOURCE_TO_CODE[src], tk, bm.LOCALE_TO_CODE[loc]))
        prev: str | None = None
        for r in rows:
            txt = str(r["text"])
            r["rubies"] = decode_ruby_annotations(str(r["ruby_json"]))
            r["version_spans"] = self._vspan(as_int(r["span_id"]), ch)
            r["pair_first_seen"] = self._vlabel(as_int(r["pair_first_seen_code"]))
            r["value_first_seen"] = self._vlabel(as_int(r["value_first_seen_code"]))
            r["diff_from_prev"] = (
                compute_diff_blocks(prev, txt, locale=loc) if prev is not None else []
            )
            prev = txt
        rows.reverse()
        return convert_rows(m.KeyHistoryEntry, rows)

    def history(
        self,
        *,
        locale: Locale,
        text_source: TextSource,
        text_key: str,
        channel: Channel = "REL",
        secondary_locale: Locale | None = None,
    ) -> m.KeyHistoryResponse:
        sec = self._val_cl(channel, locale, secondary_locale)
        sq.check_enum(text_source, ct.TEXT_SOURCES, "text_source")
        if not (tk := text_key.strip()):
            raise ValueError("text_key cannot be empty")
        with self._db_conn.acquire() as conn:
            ents = self._hist(conn, locale, text_source, tk, channel)
            sents = self._hist(conn, sec, text_source, tk, channel) if sec else []
        return m.KeyHistoryResponse(
            locale=locale,
            secondary_locale=sec,
            text_source=text_source,
            text_key=tk,
            channel=channel,
            entries=ents,
            secondary_entries=sents,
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
        sec = self._val_cl(channel, locale, secondary_locale)
        if text_source is not None:
            sq.check_enum(text_source, ct.TEXT_SOURCES, "text_source")
        if not (tk := text_key.strip()):
            raise ValueError("text_key cannot be empty")
        srcs: tuple[TextSource, ...] = ct.TEXT_SOURCES if text_source is None else (text_source,)
        pres, bpfx = (
            _pres_sql(channel, include_history),
            ("r.in_latest_beta DESC, " if channel == "BETA" else ""),
        )
        sql = (
            f"SELECT {_REC_COLS} FROM text_records r WHERE {sq.sql_in('r.text_source', len(srcs))} "
            f"AND r.text_key = ? AND r.locale = ?{f' AND {pres}' if pres else ''} "
            f"ORDER BY {bpfx}r.in_latest_rel DESC, r.pair_first_seen_code DESC, "
            f"{_SRC_RANK}, r.doc_id DESC"
        )
        rf = ResolvedTextFilter(channel, include_history, srcs, secondary_locale=sec)
        ps: list[object] = [
            *(bm.TEXT_SOURCE_TO_CODE[s] for s in srcs),
            tk,
            bm.LOCALE_TO_CODE[locale],
        ]
        hits: list[m.SearchHit] = []
        with self._db_conn.acquire() as conn:
            if recs := sq.query_dicts(conn, sql, ps):
                dids = [as_int(r["doc_id"]) for r in recs]
                dm = self._dmap(conn, dids)
                its = list(enumerate(dids))
                hyd = self._hyd_keys(
                    conn, its, dm, {i: [r] for i, r in enumerate(recs)}, locale, rf
                )
                for i, did in its:
                    if (dist := dm.get(did)) is not None:
                        hits.append(self._make_hit(dist, 0.0, 1, hyd.get(i, []), None, locale))
        return self._sr(locale, sec, channel, include_history, hits=hits)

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
        sec = self._val_cl(channel, locale, secondary_locale)
        if not (cleaned := query_text.strip()):
            return {}, False
        if len(cleaned) > tok.MAX_SEARCH_QUERY_CHARS:
            raise ValueError(f"query cannot exceed {tok.MAX_SEARCH_QUERY_CHARS} characters")
        if not (norm := ct.normalize_excel_name(filename)):
            return {}, False
        dsc, cap, fz = dict[int, float](), False, m.FuzzyQuery(text=cleaned)
        rf = ResolvedTextFilter(channel, text_sources=("TextMap",), excel_filename=norm)
        for loc in (locale, sec) if sec else (locale,):
            idx = self._idx(loc)
            srch = idx.searcher()
            res = _tv(srch, tq.build_search_query(idx, fz, rf, locale=loc), max_docs, 0)
            cap = cap or int(getattr(res, "count", None) or 0) > max_docs
            for sc, d in _ext_hits(srch, res):
                if (sf := float(sc)) > dsc.get(d, float("-inf")):
                    dsc[d] = sf
        if not dsc:
            return {}, cap
        sql = (
            "SELECT text_key, doc_id FROM text_records "
            f"WHERE text_source = {bm.TEXT_SOURCE_TEXTMAP} AND doc_id IN ({{ph}}) "
            f"AND in_latest_{channel.lower()} = 1"
        )
        ksc: dict[str, float] = {}
        with self._db_conn.acquire() as conn:
            for rtk, rdid in iter_chunked(conn, sql, list(dsc)):
                tk, s = str(rtk), dsc.get(as_int(rdid), 0.0)
                if s > ksc.get(tk, float("-inf")):
                    ksc[tk] = s
        return ksc, cap
