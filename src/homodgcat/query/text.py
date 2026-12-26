from __future__ import annotations

import re
import sqlite3
import unicodedata as ud
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import NamedTuple, cast

import tantivy
from msgspec.structs import replace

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
from homodgcat.query._sql import ResolvedTextFilter, as_int, conv, convert_rows, iter_chunked, pack
from homodgcat.query.dialogue import fetch_refs_for_keys

_WS_RE = re.compile(
    r"^[ \t\n\r\x0b\x0c\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$"
)
_REC_C = (
    "r.doc_id, r.text_key, r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta"
)
_DIST_C = """d.doc_id, d.locale, d.text_source, d.text, d.ruby_json,
d.value_first_seen_code, d.in_latest_rel, d.in_latest_beta"""
_J_CL = """JOIN text_records r ON r.doc_id = cl.new_doc_id AND r.text_key = cl.text_key
AND r.text_source = cl.text_source AND r.locale = cl.locale"""
_DOC_M = (
    f"((r.locale = {bm.LOCALE_CHS} AND {{a}}.doc_id_chs = r.doc_id) "
    f"OR (r.locale = {bm.LOCALE_EN} AND {{a}}.doc_id_en = r.doc_id))"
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
    + f" ELSE {len(ct.TEXT_SOURCE_RANK)} END"
)
_SUB_EX_SQL = f"""(r.text_source = {bm.TEXT_SOURCE_SUBTITLE} AND EXISTS (
SELECT 1 FROM quest_subtitles qs JOIN quests q ON q.channel = qs.channel
AND q.quest_id = qs.quest_id WHERE qs.channel = ? AND qs.subtitle_key = r.text_key
AND {{dm}} AND {{w}}))"""
_SEC_SQL = """SELECT r.text_key, d.doc_id, d.text, d.ruby_json, r.span_id, r.pair_first_seen_code
FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id
WHERE r.text_source = ? AND r.text_key IN ({{ph}}) AND r.locale = ? AND r.in_latest_{cs} = 1"""
_XL_REF_SQL = """SELECT er.text_key, ef.filename, er.first_line_{cs} AS first_line,
MAX(1, er.match_count_{cs}) AS match_count FROM text_excel_refs er
JOIN excel_files ef ON ef.file_id = er.file_id
WHERE er.text_key IN ({{ph}}) AND er.in_{cs} = 1 ORDER BY er.text_key, ef.filename"""
_HIST_SQL = """SELECT d.doc_id, d.text, d.ruby_json, d.value_first_seen_code,
r.pair_first_seen_code, r.span_id, r.in_latest_rel, r.in_latest_beta
FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id
WHERE r.text_source = ? AND r.text_key = ? AND r.locale = ?{cs}
ORDER BY r.pair_first_seen_code, r.doc_id"""

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _DMap = Mapping[int, _Row]
type _Cnts = Mapping[int, int]
type _RF = ResolvedTextFilter
type _Ints = Sequence[int]
type _SecK = tuple[TextSource, str]
type _SortOrd = tuple[str | None, tantivy.Order | None]
type _DocCand = tuple[float, int, int]
type _SKey = tuple[float | int, int, int, int]
type _Span = tuple[int, int]
type _OptLoc = Locale | None
type _OptChg = m.HitChange | None
type _OptTQ = m.TextQuery | None
type _HKs = list[m.HydratedKey]
type _RBy[K] = Mapping[K, list[_Row]]
type _Its[K] = Sequence[tuple[K, int]]
type _DCs = Sequence[_DocCand]
type _Srch = tantivy.Searcher
type _Q = tantivy.Query
type _SRes = tantivy.SearchResult


class _ModCand(NamedTuple):
    old_doc_id: int
    new_doc_id: int
    diff_json: str
    key_count: int
    score: float
    sort_key: int


def _find_all(hay: str, needle: str, overlap: bool = False) -> list[_Span]:
    out, pos, step = list[_Span](), 0, len(needle)
    while step and (idx := hay.find(needle, pos)) != -1:
        out.append((idx, idx + step))
        pos = idx + (1 if overlap else step)
    return out


def _hl_prep(text: str, nfkc: bool) -> tuple[str, list[_Span]]:
    if not text:
        return "", []
    if not nfkc:
        return text.lower(), [(i, i + 1) for i, ch in enumerate(text) for _ in ch.lower()]
    cs, rs, i, n = list[str](), list[_Span](), 0, len(text)
    while i < n:
        end = i + 1
        while end < n and (ud.combining(c := text[end]) or ud.category(c) in ("Mn", "Mc")):
            end += 1
        nch = ud.normalize("NFKC", text[i:end]).lower()
        cs.append(nch)
        rs.extend(((i, end),) * len(nch))
        i = end
    return "".join(cs), rs


def _lit_spans(text: str, terms: Sequence[str], cs: bool) -> list[_Span]:
    if not text or not terms:
        return []
    hay, orig = (text, None) if cs else _hl_prep(text, False)
    sp = [s for t in terms if t and (n := t if cs else t.lower()) for s in _find_all(hay, n)]
    return sp if orig is None or len(hay) == len(text) else [r for s, e in sp for r in orig[s:e]]


def _fuzzy_hits(clean: str, term: str, loc: Locale) -> tuple[int, list[_Span]]:
    pri, alt = tq.unquoted_lit_variants(term, loc)
    lit = [s for t in pri for s in _find_all(clean, t)]
    if not lit and alt:
        lit = _find_all(clean, alt[0])
    if lit:
        return 3, lit
    if loc == "EN":
        ws = tq.SEG_RE.findall(tq.POSS_RE.sub("", term))
        if not (qs := list(dict.fromkeys(s for w in ws if (s := tq.en_stem_word(w))))):
            return 0, []

        def _ok(q: str, d: str) -> bool:
            if d == q or ((ql := len(q)) >= 4 and d.startswith(q)):
                return True
            for n in (ql - 1, ql, ql + 1) if ql >= 4 else ():
                if n > len(d):
                    continue
                t, lim = d[:n], min(ql, n)
                i = next((k for k in range(lim) if q[k] != t[k]), lim)
                tail = q[i:] == t[i + 1 :] if ql < n else q[i + 1 :] == t[i + (ql == n) :]
                tr = ql == n and i + 1 < ql and (q[i], q[i + 1]) == (t[i + 1], t[i])
                if i == lim or tail or (tr and q[i + 2 :] == t[i + 2 :]):
                    return True
            return False

        en = [
            mo.span()
            for mo in tq.SEG_RE.finditer(clean)
            if (d := tq.en_stem_word(mo.group(0))) and any(_ok(q, d) for q in qs)
        ]
        return (2, en) if en else (0, [])
    if not tok.has_cjk(term):
        return 0, []
    uni, nl = tok.tokenize_unigram(term), len(clean)
    ml = len(uni)
    if ml >= 2 and len(set(uni)) >= 2:
        hs: list[_Span] = []
        for i, ch in enumerate(clean if ml <= nl else ""):
            if ch != uni[0]:
                continue
            pos, gaps, ms = i, 0, [i]
            for tc in uni[1:]:
                lim = min(nl, pos + 4 - gaps)
                if (f := next((k for k in range(pos + 1, lim) if clean[k] == tc), -1)) == -1:
                    break
                gaps, pos = gaps + f - pos - 1, f
                ms.append(pos)
            else:
                hs.extend((k, k + 1) for k in ms)
        if not hs and tq.CHS_HAMMING1_MIN_LEN <= ml <= tq.CHS_HAMMING1_MAX_LEN:
            for d in range(ml):
                pfx, sfx = "".join(uni[:d]), "".join(uni[d + 1 :])
                if len(set(pfx + sfx)) < 2:
                    continue
                if not pfx or not sfx:
                    hs.extend(_find_all(clean, pfx or sfx, True))
                elif nl >= ml:
                    for s, e in _find_all(clean, pfx, True):
                        if (se := e + 1 + len(sfx)) <= nl and clean[e + 1 : se] == sfx:
                            hs.extend(((s, e), (e + 1, se)))
        if hs:
            return 2, hs
    if bs := [s for b in dict.fromkeys(tok.tokenize_bigram(term)) for s in _find_all(clean, b)]:
        return 1, bs
    u_cs = [c for c in dict.fromkeys(uni) if ml == 1 or not c.isascii()]
    return (0, [s for c in u_cs for s in _find_all(clean, c)]) if ml <= 6 else (0, [])


def _highlights(
    text: str, rubies: Sequence[RubyAnnotation], query: _OptTQ, loc: Locale
) -> sq.HlOut:
    if query is None:
        return [], []
    segs = [text, *(r.text for r in rubies)]
    if isinstance(query, m.ExactQuery):
        cs = query.case_sensitive
        if not (hays := [s if cs else s.lower() for s in segs if s]):
            return [], []
        cache: dict[str, bool] = {}

        def _ev(node: m.ExactExpr) -> tuple[bool, list[str]]:
            if isinstance(node, m.ExactTerm):
                if node.text not in cache:
                    n = node.text if cs else node.text.lower()
                    cache[node.text] = bool(n) and any(n in h for h in hays)
                return (True, [node.text]) if cache[node.text] else (False, [])
            if isinstance(node, m.ExactOr):
                hs = [ts for c in node.clauses for ok, ts in (_ev(c),) if ok]
                return bool(hs), [t for g in hs for t in g]
            res = [_ev(c) for c in node.clauses]
            ok = bool(res) and all(o for o, _ in res) and not any(_ev(ex)[0] for ex in node.exclude)
            return (True, [t for _, ts in res for t in ts]) if ok else (False, [])

        ok, ts = _ev(query.expr)
        if not (ok and (uts := list(dict.fromkeys(ts)))):
            return [], []
        raw = [_lit_spans(s, uts, cs) for s in segs]
    else:
        raw_p = tok.parse_fuzzy_query(query.text)
        if not (parts := [p for p in raw_p if p.quoted or tok.tokenize_unigram(p.text)]):
            return [], []
        qt = list(dict.fromkeys(p.text for p in parts if p.quoted))
        ut = list(dict.fromkeys(p.text for p in parts if not p.quoted))
        raw = [_lit_spans(seg, qt, False) if qt and seg else [] for seg in segs]
        if ut:
            norm = [_hl_prep(seg, loc != "CHS") for seg in segs]
            for rt in ut:
                if not (t := rt.lower() if loc == "CHS" else tok.normalize_for_search(rt)):
                    continue
                per = [_fuzzy_hits(c, t, loc) if c else (0, []) for c, _ in norm]
                best = max((tr for tr, sp in per if sp), default=0)
                for idx, (tr, sp) in enumerate(per):
                    if sp and not (best >= 1 and tr == 0):
                        raw[idx].extend(r for s, e in sp for r in norm[idx][1][s:e])
    spans: list[list[m.HighlightSpan]] = []
    for grp in raw:
        mrg: list[_Span] = []
        for s, e in sorted(grp):
            if mrg and s <= mrg[-1][1]:
                mrg[-1] = (mrg[-1][0], max(mrg[-1][1], e))
            else:
                mrg.append((s, e))
        spans.append([m.HighlightSpan(start=s, end=e) for s, e in mrg])
    return spans[0], [m.RubyHighlight(ruby_index=i, spans=s) for i, s in enumerate(spans[1:]) if s]


def _skey(sort: SearchSort, sc: float, sk: int, grp: int, did: int, oid: int) -> _SKey:
    return (-sc if sort == "relevance" else (-sk if sort in _DESC else sk), grp, did, oid)


def _pres(ch: Channel, hist: bool) -> str:
    return f"r.in_latest_{ch.lower()} = 1" if not hist else ("r.has_rel = 1" if ch == "REL" else "")


def _kord(ch: Channel) -> str:
    return f"r.ref_kind_{ch.lower()} DESC, r.pair_first_seen_code DESC, r.text_key"


def _fs_sql(col: str, rf: _RF, cls: list[str], ps: list[int | str]) -> None:
    for op, c in ((">=", rf.first_seen_min_code), ("<=", rf.first_seen_max_code)):
        if c is not None:
            cls.append(f"{col} {op} ?")
            ps.append(c)


def _hit(
    dist: _Row, sc: float, kcnt: int, ks: _HKs, q: _OptTQ, loc: Locale, chg: _OptChg = None
) -> m.SearchHit:
    rub = decode_ruby_annotations(str(dist["ruby_json"]))
    thl, rhl = _highlights(str(dist["text"]), rub, q, loc)
    d = {**dist, "rubies": rub, "score": sc, "total_key_count": kcnt, "keys": ks}
    d["text_highlights"], d["ruby_highlights"], d["change"] = thl, rhl, chg
    return conv(m.SearchHit, d)


def _val_query(q: _OptTQ, loc: Locale) -> None:
    if q is None:
        return
    mx = tok.MAX_SEARCH_QUERY_CHARS

    def _chk(txt: str, name: str, blank: bool) -> None:
        sq.reject(blank, f"{name}.text cannot be blank")
        sq.reject(len(txt) > mx, f"{name}.text cannot exceed {mx} characters")

    if isinstance(q, m.FuzzyQuery):
        sq.check_enum(q.operator, ("and", "or"), "operator")
        _chk(q.text, "FuzzyQuery", not q.text.strip())
        return
    if not isinstance(q, m.ExactQuery):
        raise TypeError(f"query must be FuzzyQuery, ExactQuery, or None, got {type(q).__name__}")
    if q.case_sensitive and loc == "CHS":
        raise ValueError("case_sensitive=True is only supported for locale='EN'")
    leaves, md, mt = 0, tok.MAX_EXACT_DEPTH, tok.MAX_EXACT_TERMS

    def _walk(node: m.ExactExpr, d: int) -> None:
        nonlocal leaves
        sq.reject(d > md, f"ExactQuery nesting depth cannot exceed {md}")
        if isinstance(node, m.ExactTerm):
            _chk(node.text, "ExactTerm", _WS_RE.fullmatch(node.text) is not None)
            sq.reject((leaves := leaves + 1) > mt, f"ExactQuery cannot exceed {mt} terms")
            return
        if not isinstance(node, (m.ExactAnd, m.ExactOr)):
            raise TypeError(f"Unsupported ExactExpr node: {type(node).__name__}")
        sq.reject(not node.clauses, f"{type(node).__name__}.clauses cannot be empty")
        for c in node.clauses if isinstance(node, m.ExactOr) else (*node.clauses, *node.exclude):
            _walk(c, d + 1)

    _walk(q.expr, 1)


def _val_filters(
    req: m.TextFilterBase, has_beta: bool, has_dlg: Callable[[Channel], bool], loc: _OptLoc = None
) -> _RF:
    ch, ce = sq.validate_channel(req.channel, has_beta=has_beta), sq.check_enum
    sec = sq.validate_secondary_locale(req.secondary_locale, loc)
    srcs = tuple(dict.fromkeys(ce(s, ct.TEXT_SOURCES, "text_source") for s in req.text_sources))
    ce(req.first_seen_kind, ("value", "pair"), "first_seen_kind")
    if req.changelog is not None:
        ce(req.changelog, ("added", "modified", "all"), "changelog")
        sq.reject(req.include_history, "Cannot combine changelog with include_history=True")
    mn = encode_version(req.first_seen_min) if req.first_seen_min is not None else None
    mx = encode_version(req.first_seen_max) if req.first_seen_max is not None else None
    if mn is not None and mx is not None and mn > mx:
        raise ValueError("first_seen_min cannot be greater than first_seen_max")
    rko = ("excel", "dialogue", "none")
    rks = tuple(dict.fromkeys(ce(r, rko, "ref_kind") for r in req.ref_kinds))
    spk = sq.clean_str(req.speaker_name, "speaker_name")
    conts = (req.collection_id, req.chapter_id, req.activity_id)
    dlg_f = any(v is not None for v in (spk, req.talk_role_id, *conts))
    if (dlg_f or "dialogue" in rks) and not has_dlg(ch):
        raise ValueError(f"Dialogue filters are not available on the {ch} channel")
    xfn = ct.normalize_excel_name(req.excel_filename) if req.excel_filename is not None else None
    if req.excel_filename is not None:
        sq.reject(not xfn, "excel_filename cannot be empty")
        sq.reject(dlg_f, "Cannot combine excel_filename with dialogue filters")
        if rks and set(rks) != {"excel"}:
            raise ValueError("excel_filename can only be combined with ref_kinds=['excel']")
    if dlg_f and rks and set(rks) != {"dialogue"}:
        raise ValueError("Dialogue sub-filters can only be combined with ref_kinds=['dialogue']")
    if spk is not None and req.talk_role_id is not None:
        raise ValueError("Cannot specify both speaker_name and talk_role_id")
    if sum(v is not None for v in conts) > 1:
        msg = "Cannot specify more than one of collection_id, chapter_id, and activity_id"
        raise ValueError(msg)
    trid, cid = (
        sq.clean_str(req.talk_role_id, "talk_role_id"),
        sq.clean_str(req.collection_id, "collection_id"),
    )
    v1 = (ch, req.include_history, srcs, req.first_seen_kind, mn, mx, rks, xfn)
    return ResolvedTextFilter(*v1, spk, trid, cid, req.chapter_id, req.activity_id, sec)


def _cl_where(
    ch: Channel, kind: ChangeKind | None, oid: int | None, loc: _OptLoc = None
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
    cls, ps, cs = list[str](), list[int | str](), rf.channel.lower()
    if pr := _pres(rf.channel, rf.include_history):
        cls.append(pr)
    if rf.first_seen_kind == "pair":
        _fs_sql("r.pair_first_seen_code", rf, cls, ps)
    rcol = f"r.ref_kind_{cs}"
    if rf.ref_kinds:
        cds = [bm.REF_KIND_TO_CODE[rk] for rk in rf.ref_kinds]
        cls.append(sq.sql_in(rcol, len(cds)))
        ps.extend(cds)
    if rf.excel_filename is not None:
        esql = (
            f"{rcol} = {bm.REF_KIND_EXCEL} AND EXISTS (SELECT 1 FROM text_excel_refs er "
            "JOIN excel_files ef ON ef.file_id = er.file_id WHERE er.text_key = r.text_key "
            f"AND ef.filename = ? AND er.in_{cs} = 1)"
        )
        cls.append(esql)
        ps.append(rf.excel_filename)
    lcl, lp = sq.ref_filter_sql(rf, rf.channel)
    if lcl:
        dlw = f"dl.text_key = r.text_key AND {_DOC_M.format(a='dl')} AND {' AND '.join(lcl)}"
        lex = (
            f"({rcol} = {bm.REF_KIND_DIALOGUE} AND EXISTS "
            f"(SELECT 1 FROM dialogue_lines dl WHERE {dlw}))"
        )
        no_spk = rf.speaker_ids is None and rf.talk_role_id is None and not rf.ref_kinds
        if no_spk and (not rf.text_sources or "Subtitle" in rf.text_sources):
            scl, sp = sq.ref_filter_sql(rf, rf.channel, is_sub=True)
            sex = _SUB_EX_SQL.format(dm=_DOC_M.format(a="qs"), w=" AND ".join(scl))
            cls.append(f"({lex} OR {sex})")
            ps.extend((*lp, rf.channel, *sp))
        else:
            cls.append(lex)
            ps.extend(lp)
    if include_cl and rf.changelog_channel is not None:
        cc, cp = _cl_where(rf.changelog_channel, rf.changelog_kind, rf.changelog_old_doc_id)
        cc.append("cl.new_doc_id = r.doc_id AND cl.text_key = r.text_key")
        cc.append("cl.text_source = r.text_source")
        cls.append(f"EXISTS (SELECT 1 FROM changelog_entries cl WHERE {' AND '.join(cc)})")
        ps.extend(cp)
    return (" AND " + " AND ".join(cls)) if cls else "", ps


def _rd_titles(
    conn: _Conn, ks: Sequence[str], loc: Locale, ch: Channel, hist: bool = False
) -> dict[str, str]:
    if not ks:
        return {}
    is_b = ch == "BETA"
    te = "COALESCE(title_beta, title_rel)" if is_b else "title_rel"
    cond = ("(in_beta = 1 OR in_rel = 1)" if hist else "in_beta = 1") if is_b else "in_rel = 1"
    sql = (
        f"SELECT text_key, {te} FROM readable_titles "
        f"WHERE locale = ? AND text_key IN ({{ph}}) AND {cond}"
    )
    lc = (bm.LOCALE_TO_CODE[loc],)
    return {str(k): str(t) for k, t in iter_chunked(conn, sql, ks, lc) if t is not None}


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


class TextService(sq.ServiceBase):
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

    def _vlabel(self, c: int) -> str:
        return self._vlabels.get(c, str(c))

    def _set_meta(self, r: _Row, ch: Channel, with_ruby: bool = False) -> None:
        r["pair_first_seen"] = self._vlabel(as_int(r["pair_first_seen_code"]))
        p = self._vspans.get(as_int(r["span_id"]))
        r["version_spans"] = "" if p is None else p[0 if ch == "REL" else 1]
        if with_ruby:
            r["rubies"] = decode_ruby_annotations(str(r["ruby_json"]))

    def _resolve_spk(self, rf: _RF, loc: Locale, conn: _Conn | None = None) -> _RF:
        if rf.speaker_name is None:
            return rf
        if not (norm := tok.normalize_for_search(rf.speaker_name).strip()):
            return replace(rf, speaker_ids=())
        sql = (
            f"SELECT speaker_id FROM speakers WHERE in_{rf.channel.lower()} = 1 "
            f"AND name_{loc.lower()}_norm = ? ORDER BY speaker_id"
        )
        rows = conn.execute(sql, (norm,)).fetchall() if conn is not None else self._qd(sql, (norm,))
        sids = tuple(as_int(r[0] if isinstance(r, tuple) else r["speaker_id"]) for r in rows)
        return replace(rf, speaker_ids=sids)

    def _dmap(self, conn: _Conn, dids: _Ints) -> dict[int, _Row]:
        if not dids:
            return {}
        sql = f"SELECT {_DIST_C} FROM distinct_texts d WHERE d.doc_id IN ({{ph}})"
        out: dict[int, _Row] = {}
        for r in sq.chunked_dicts(conn, sql, dids):
            r["locale"] = bm.CODE_TO_LOCALE[as_int(r["locale"])]
            r["text_source"] = bm.CODE_TO_TEXT_SOURCE[as_int(r["text_source"])]
            r["value_first_seen"] = self._vlabel(as_int(r["value_first_seen_code"]))
            out[as_int(r["doc_id"])] = r
        return out

    def _count_docs(self, conn: _Conn, dids: _Ints, rf: _RF, loc: _OptLoc = None) -> dict[int, int]:
        if not dids:
            return {}
        uids = sorted(set(dids))
        if rf.changelog_channel and loc and len(uids) > sq.IN_CHUNK_SIZE:
            rw, rp = _rec_filter_sql(rf, False)
            cch, ckd, coid = rf.changelog_channel, rf.changelog_kind, rf.changelog_old_doc_id
            cc, cp = _cl_where(cch, ckd, coid, loc)
            sql = (
                f"SELECT cl.new_doc_id, COUNT(*) FROM changelog_entries cl {_J_CL} "
                f"WHERE {' AND '.join(cc)}{rw} GROUP BY cl.new_doc_id"
            )
            allow, rows = set(uids), conn.execute(sql, [*cp, *rp])
            return {d: as_int(n) for rd, n in rows if (d := as_int(rd)) in allow}
        ew, fp = _rec_filter_sql(rf)
        sql = f"""SELECT r.doc_id, COUNT(*) FROM text_records r
WHERE r.doc_id IN ({{ph}}){ew} GROUP BY r.doc_id"""
        return {as_int(d): as_int(n) for d, n in iter_chunked(conn, sql, uids, sfx=fp)}

    def _fetch_pages(
        self, conn: _Conn, dids: _Ints, rf: _RF, lim: int | None, off: int = 0
    ) -> dict[int, list[_Row]]:
        uids = list(dict.fromkeys(dids))
        if not uids or lim == 0:
            return {d: [] for d in uids}
        ew, fp, ord_s = *_rec_filter_sql(rf), _kord(rf.channel)
        phs = (_B_PHASES if rf.channel == "BETA" else _R_PHASES) if rf.include_history else ("",)
        out: dict[int, list[_Row]] = {}
        for d in uids:
            acc, rl, ro = list[_Row](), lim, off
            for ph in phs:
                if rl is not None and rl <= 0:
                    break
                w = f"r.doc_id = ?{ph}{ew}"
                if ro > 0 and len(phs) > 1:
                    csql = f"SELECT COUNT(*) FROM text_records r WHERE {w}"
                    if (cnt := sq.scalar_int(conn, csql, [d, *fp])) <= ro:
                        ro -= cnt
                        continue
                sql = (
                    f"SELECT {_REC_C} FROM text_records r "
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
        sc, sql = bm.LOCALE_TO_CODE[sec], _SEC_SQL.format(cs=ch.lower())
        srows, found = dict[_SecK, _Row](), defaultdict[TextSource, list[str]](list)
        for s, ks in by_s.items():
            for r in sq.chunked_dicts(conn, sql, ks, (bm.TEXT_SOURCE_TO_CODE[s],), (sc,)):
                tk = str(r["text_key"])
                srows[(s, tk)] = r
                found[s].append(tk)
        stits = _rd_titles(conn, found.get("Readable", ()), sec, ch)
        scl, oids = dict[_SecK, tuple[object, int | None, str]](), list[int]()
        if cl_ch and srows:
            for s, ks in found.items():
                src_c = bm.TEXT_SOURCE_TO_CODE[s]
                for tk, ck, oid, _, dj in sq.fetch_cl_entries(conn, cl_ch, sec, src_c, ks):
                    oi = sq.opt_int(oid)
                    scl[(s, str(tk))] = (ck, oi, str(dj))
                    if ck == "modified" and oi is not None:
                        oids.append(oi)
        ots, out = sq.fetch_old_texts(conn, oids), dict[_SecK, m.SecondaryText]()
        for pk, r in srows.items():
            chg: _OptChg = None
            if cr := scl.get(pk):
                op = ots.get(cr[1]) if cr[1] is not None else None
                chg = sq.build_hit_change(cr[0], cr[1], str(r["text"]), sec, op, cr[2])
            self._set_meta(r, ch, True)
            r["readable_title"] = stits.get(pk[1]) if pk[0] == "Readable" else None
            r["change"] = chg
            out[pk] = conv(m.SecondaryText, r)
        return out

    def _hyd_keys[K](
        self, conn: _Conn, its: _Its[K], dm: _DMap, rby: _RBy[K], loc: Locale, rf: _RF
    ) -> dict[K, _HKs]:
        ic = "in_latest_beta" if rf.channel == "BETA" else "in_latest_rel"
        allow_d = self._db_conn.has_dialogue(rf.channel)
        rdk, xlk, secp = list[str](), list[str](), list[_SecK]()
        ddocs, sdocs = dict[str, int](), dict[str, int]()
        for ik, did in its:
            if (dist := dm.get(did)) is None:
                continue
            src = cast("TextSource", dist["text_source"])
            for r in rby.get(ik, ()):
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
            for row in sq.chunked_dicts(conn, _XL_REF_SQL.format(cs=rf.channel.lower()), xlk):
                xlr[str(row["text_key"])].append(conv(m.ExcelRef, row))
        sec_l, cl_c = rf.secondary_locale, rf.changelog_channel
        secm = self._hyd_sec(conn, secp, sec_l, rf.channel, cl_c) if secp and sec_l else {}
        drefs = fetch_refs_for_keys(conn, self._db_conn, False, list(ddocs), rf, loc, ddocs)
        srefs = fetch_refs_for_keys(conn, self._db_conn, True, list(sdocs), rf, loc, sdocs)
        out: dict[K, _HKs] = {}
        for ik, did in its:
            if (dist := dm.get(did)) is None:
                continue
            src, rs = cast("TextSource", dist["text_source"]), rby.get(ik, ())
            is_tm = src == "TextMap"
            ref_m = drefs if is_tm else (srefs if src == "Subtitle" else None)
            for r in rs:
                inc, tk = bool(r[ic]), str(r["text_key"])
                self._set_meta(r, rf.channel)
                r["readable_title"] = rdt.get(tk) if src == "Readable" else None
                r["excel_refs"] = [*xlr[tk]] if is_tm and inc else []
                r["secondary"] = secm.get((src, tk)) if sec_l and inc else None
                r["dialogue_refs"] = [*ref_m.get(tk, ())] if allow_d and inc and ref_m else []
            out[ik] = convert_rows(m.HydratedKey, rs)
        return out

    def _hyd_docs(
        self, cands: _DCs, cnts: _Cnts, req: m.SearchRequest, rf: _RF, chg: _OptChg = None
    ) -> list[m.SearchHit]:
        if not cands:
            return []
        dids = [d for _, _, d in cands]
        with self._db_conn.acquire() as conn:
            dm, pgs = self._dmap(conn, dids), self._fetch_pages(conn, dids, rf, req.key_limit)
            hyd = self._hyd_keys(conn, [(d, d) for d in dids], dm, pgs, req.locale, rf)
        q, loc = req.query, req.locale
        return [
            _hit(dist, sc, cnts.get(d, 0), hyd.get(d, []), q, loc, chg)
            for sc, _, d in cands
            if (dist := dm.get(d)) is not None
        ]

    def _hyd_mods(
        self, grps: Sequence[_ModCand], req: m.SearchRequest, rf: _RF
    ) -> list[m.SearchHit]:
        if not grps:
            return []
        ch = rf.channel
        nhf = replace(rf, include_history=False, changelog_channel=ch, changelog_kind="modified")
        rw, rp = _rec_filter_sql(nhf, False)
        sql = f"""SELECT {_REC_C} FROM changelog_entries cl {_J_CL} WHERE cl.channel = ?
AND cl.locale = ? AND cl.change_kind = 'modified' AND cl.new_doc_id = ? AND cl.old_doc_id = ?{rw}
ORDER BY {_kord(ch)} LIMIT ?"""
        klim, lc = (-1 if req.key_limit is None else req.key_limit), bm.LOCALE_TO_CODE[req.locale]
        pairs = list(dict.fromkeys((g.old_doc_id, g.new_doc_id) for g in grps))
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, [d for g in grps for d in (g.new_doc_id, g.old_doc_id)])
            pgs: dict[tuple[int, int], list[_Row]] = {}
            for o, n in pairs:
                ps = [ch, lc, n, o, *rp, klim]
                pgs[(o, n)] = [] if req.key_limit == 0 else sq.query_dicts(conn, sql, ps)
            its = [((g.old_doc_id, g.new_doc_id), g.new_doc_id) for g in grps]
            hyd = self._hyd_keys(conn, its, dm, pgs, req.locale, nhf)
        hits, q, loc = list[m.SearchHit](), req.query, req.locale
        hl = partial(_highlights, query=q, loc=loc)
        for g in grps:
            if (nd := dm.get(g.new_doc_id)) is None:
                continue
            od, oid, dj = dm.get(g.old_doc_id), g.old_doc_id, g.diff_json
            op = (str(od["text"]), str(od["ruby_json"])) if od else None
            chg = sq.build_hit_change("modified", oid, str(nd["text"]), loc, op, dj, hl)
            ks = hyd.get((oid, g.new_doc_id), [])
            hits.append(_hit(nd, g.score, g.key_count, ks, q, loc, chg))
        return hits

    def _search_docs(
        self, req: m.SearchRequest, rf: _RF, sort: SearchSort, lim: int | None, off: int
    ) -> tuple[int, list[_DocCand], dict[int, int]]:
        idx = self._idx(req.locale)
        srch, ord_, is_r = idx.searcher(), tq.SORT_SPECS[sort], sort == "relevance"
        cch, ckd = rf.changelog_channel, rf.changelog_kind
        stok = f"{cch.lower()}:{ckd}" if cch and ckd else None
        qobj = tq.build_search_query(idx, req.query, rf, locale=req.locale, cl_tok=stok)
        spk = rf.speaker_ids is not None or rf.talk_role_id is not None
        cont = any(v is not None for v in (rf.collection_id, rf.chapter_id, rf.activity_id))
        has_fs = rf.first_seen_min_code is not None or rf.first_seen_max_code is not None
        pair = rf.first_seen_kind == "pair" and has_fs
        extra = spk or cont or rf.excel_filename is not None or bool(rf.ref_kinds)
        over = (pair or extra) if cch is not None else ((spk and cont) or (pair and extra))
        if over:
            raw = _all_hits(srch, qobj, (None, None) if lim == 0 else ord_, 1)
            tot = 0
        else:
            unb = lim == 0 or lim is None
            res = _tv(srch, qobj, 1 if unb else lim, 0 if unb else off, ord_)
            tot = int(getattr(res, "count", None) or 0)
            if unb:
                if lim == 0 or tot == 0 or off >= tot:
                    return tot, [], {}
                if not (off == 0 and tot == 1 and res.hits):
                    res = _tv(srch, qobj, tot - off, off, ord_, False)
            raw = _ext_hits(srch, res)
        if not raw:
            return tot, [], {}
        with self._db_conn.acquire() as conn:
            cnts = self._count_docs(conn, [d for _, d in raw], rf, req.locale)
        if over and lim == 0:
            return len(cnts), [], {}
        val = [(float(v), 0, d) if is_r else (0.0, int(v), d) for v, d in raw if d in cnts]
        if not over:
            return tot, val[:lim] if lim is not None else val, cnts
        pg = sq.slice_page(val, off, lim)
        return len(val), pg, {d: cnts[d] for _, _, d in pg}

    def _collect_mod(self, req: m.SearchRequest, rf: _RF, sort: SearchSort) -> list[_ModCand]:
        idx = self._idx(req.locale)
        srch, ord_ = idx.searcher(), tq.SORT_SPECS[sort]
        nsc, osc = dict[int, float](), dict[int, float]()
        if req.query is not None:
            tk_ = f"{rf.channel.lower()}:modified"
            nq = tq.build_search_query(idx, req.query, rf, locale=req.locale, cl_tok=tk_)
            oq = tq.build_old_changelog_query(idx, req.query, rf, locale=req.locale)
            nsc = {d: float(s) for s, d in _all_hits(srch, nq)}
            osc = {d: float(s) for s, d in _all_hits(srch, oq)}
            if not nsc and not osc:
                return []
        rw, rp = _rec_filter_sql(replace(rf, include_history=False), False)
        cls = [
            "cl.channel = ? AND cl.locale = ?",
            "cl.change_kind = 'modified' AND cl.old_doc_id IS NOT NULL",
        ]
        ps: list[int | str] = [rf.channel, bm.LOCALE_TO_CODE[req.locale]]
        if 1 <= len(rf.text_sources) < 3:
            cls.append(sq.sql_in("d.text_source", len(rf.text_sources)))
            ps.extend(bm.TEXT_SOURCE_TO_CODE[s] for s in rf.text_sources)
        if rf.first_seen_kind == "value":
            _fs_sql("d.value_first_seen_code", rf, cls, ps)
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
        sql = f"""SELECT cl.old_doc_id, cl.new_doc_id, MIN(cl.diff_json), COUNT(*)
FROM changelog_entries cl JOIN distinct_texts d ON d.doc_id = cl.new_doc_id {_J_CL}
WHERE {" AND ".join(cls)}{rw} GROUP BY cl.old_doc_id, cl.new_doc_id"""
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, [*ps, *rp]).fetchall()
        grps = [(as_int(ro), as_int(rn), str(dj), as_int(c)) for ro, rn, dj, c in rows]
        if py_f:
            grps = [g for g in grps if g[1] in nsc or g[0] in osc]
        if not grps:
            return []
        sks: dict[int, int] = {}
        if ord_[0] is not None and ord_[1] is not None:
            mq = tq.build_changelog_scope_query(idx.schema, channel=rf.channel, scope="modified")
            sks = {d: int(k) for k, d in _all_hits(srch, mq, ord_, max(len(grps) + 64, 2_048))}
        is_r = sort == "relevance"
        cands = [
            _ModCand(o, n, dj, c, max(nsc.get(n, 0.0), osc.get(o, 0.0)) * is_r, sks.get(n, 0))
            for o, n, dj, c in grps
        ]
        cands.sort(key=lambda c: _skey(sort, c.score, c.sort_key, 0, c.new_doc_id, c.old_doc_id))
        return cands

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
        bv = (req.query, req.locale, rf.secondary_locale, req.channel, req.include_history)
        tail = (req.changelog, sort, req.limit, req.offset, req.key_limit, 0, [])
        base = pack(m.SearchResponse, *bv, *tail)
        if (rf := self._resolve_spk(rf, req.locale)).speaker_ids == ():
            return base
        arf = replace(rf, changelog_channel=req.channel, changelog_kind="added")
        if req.changelog in (None, "added"):
            act = arf if req.changelog == "added" else rf
            tot, cands, cnts = self._search_docs(req, act, sort, req.limit, req.offset)
            chg = m.AddedChange() if req.changelog == "added" else None
            return replace(base, total=tot, hits=self._hyd_docs(cands, cnts, req, act, chg))
        mods = self._collect_mod(req, rf, sort)
        if req.changelog == "modified":
            msl = sq.slice_page(mods, req.offset, req.limit)
            return replace(base, total=len(mods), hits=self._hyd_mods(msl, req, rf))
        mtot = len(mods)
        if empty_q:
            msl = sq.slice_page(mods, req.offset, req.limit) if req.offset < mtot else []
            alim = None if req.limit is None else max(0, req.limit - len(msl))
            atot, ac, acn = self._search_docs(req, arf, sort, alim, max(0, req.offset - mtot))
            hs = self._hyd_mods(msl, req, rf) + self._hyd_docs(ac, acn, req, arf, m.AddedChange())
            return replace(base, total=mtot + atot, hits=hs)
        needed = None if req.limit is None else (req.offset + req.limit if req.limit else 0)
        atot, ac, acn = self._search_docs(req, arf, sort, needed, 0)
        total = mtot + atot
        if req.limit == 0 or total == 0:
            return replace(base, total=total)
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
        return replace(base, total=total, hits=[h for k in ks_ if (h := by_k.get(k))])

    def doc_keys(self, request: m.DocKeysRequest) -> m.DocKeysResponse:
        req = request
        if req.locale is not None:
            sq.validate_locale(req.locale)
        sq.validate_bound(req.limit, self._limits.max_doc_keys_limit)
        sq.validate_bound(req.offset, self._limits.max_doc_keys_offset, "offset")
        rf = _val_filters(req, self._has_beta, self._db_conn.has_dialogue, req.locale)
        if req.change_kind is not None:
            sq.check_enum(req.change_kind, sq.CHANGE_KINDS, "change_kind")
            sq.reject(req.changelog is None, "change_kind requires changelog to be set")
            if req.changelog in ("added", "modified") and req.change_kind != req.changelog:
                msg = f"change_kind={req.change_kind!r} conflicts with changelog={req.changelog!r}"
                raise ValueError(msg)
        if req.old_doc_id is not None:
            if req.changelog not in ("modified", "all"):
                raise ValueError("old_doc_id requires changelog='modified' or 'all'")
            if req.change_kind == "added":
                raise ValueError("Cannot combine old_doc_id with change_kind='added'")
        did = req.doc_id
        empty = pack(m.DocKeysResponse, did, rf.secondary_locale, req.limit, req.offset, 0, [])
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, [did])
            if (dist := dm.get(did)) is None:
                return empty
            dloc = cast("Locale", dist["locale"])
            if req.locale is None:
                sq.validate_secondary_locale(rf.secondary_locale, dloc)
            v_fs = as_int(dist["value_first_seen_code"])
            mn, mx = rf.first_seen_min_code, rf.first_seen_max_code
            fs_bad = rf.first_seen_kind == "value" and (
                (mn is not None and v_fs < mn) or (mx is not None and v_fs > mx)
            )
            bad_s = rf.text_sources and dist["text_source"] not in rf.text_sources
            if (req.locale and req.locale != dloc) or bad_s or fs_bad:
                return empty
            if (rf := self._resolve_spk(rf, dloc, conn)).speaker_ids == ():
                return empty
            if (cl := req.changelog) is not None:
                fb: ChangeKind | None = req.change_kind or (None if cl == "all" else cl)
                ck: ChangeKind | None = "modified" if req.old_doc_id is not None else fb
                c_, o_ = req.channel, req.old_doc_id
                rf = replace(rf, changelog_channel=c_, changelog_kind=ck, changelog_old_doc_id=o_)
            if did not in (tots := self._count_docs(conn, [did], rf)):
                return empty
            pgs = self._fetch_pages(conn, [did], rf, req.limit, req.offset)
            hyd = self._hyd_keys(conn, [(did, did)], dm, pgs, dloc, rf)
        return replace(empty, total=tots[did], keys=hyd.get(did, []))

    def _hist(
        self, conn: _Conn, loc: Locale, src: TextSource, tk: str, ch: Channel
    ) -> list[m.KeyHistoryEntry]:
        sql = _HIST_SQL.format(cs=" AND r.has_rel = 1" if ch == "REL" else "")
        rows = sq.query_dicts(conn, sql, (bm.TEXT_SOURCE_TO_CODE[src], tk, bm.LOCALE_TO_CODE[loc]))
        prev: str | None = None
        for r in rows:
            txt = str(r["text"])
            self._set_meta(r, ch, True)
            r["value_first_seen"] = self._vlabel(as_int(r["value_first_seen_code"]))
            r["diff_from_prev"] = [] if prev is None else compute_diff_blocks(prev, txt, locale=loc)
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
        secondary_locale: _OptLoc = None,
    ) -> m.KeyHistoryResponse:
        sec = self._val_cl(channel, locale, secondary_locale)
        sq.check_enum(text_source, ct.TEXT_SOURCES, "text_source")
        tk = sq.clean_str(text_key, "text_key") or ""
        with self._db_conn.acquire() as conn:
            ents = self._hist(conn, locale, text_source, tk, channel)
            sents = self._hist(conn, sec, text_source, tk, channel) if sec else []
        return pack(m.KeyHistoryResponse, locale, sec, text_source, tk, channel, ents, sents)

    def lookup_key(
        self,
        text_key: str,
        *,
        locale: Locale,
        text_source: TextSource | None = None,
        channel: Channel = "REL",
        include_history: bool = False,
        secondary_locale: _OptLoc = None,
    ) -> m.SearchResponse:
        sec = self._val_cl(channel, locale, secondary_locale)
        if text_source is not None:
            sq.check_enum(text_source, ct.TEXT_SOURCES, "text_source")
        tk = sq.clean_str(text_key, "text_key") or ""
        srcs: tuple[TextSource, ...] = ct.TEXT_SOURCES if text_source is None else (text_source,)
        pr = _pres(channel, include_history)
        pres = f" AND {pr}" if pr else ""
        bpfx = "r.in_latest_beta DESC, " if channel == "BETA" else ""
        sql = f"""SELECT {_REC_C} FROM text_records r WHERE {sq.sql_in("r.text_source", len(srcs))}
AND r.text_key = ? AND r.locale = ?{pres} ORDER BY {bpfx}r.in_latest_rel DESC,
r.pair_first_seen_code DESC, {_SRC_RANK}, r.doc_id DESC"""
        rf = ResolvedTextFilter(channel, include_history, srcs, secondary_locale=sec)
        scodes = [bm.TEXT_SOURCE_TO_CODE[s] for s in srcs]
        ps: list[object] = [*scodes, tk, bm.LOCALE_TO_CODE[locale]]
        dm, its, hyd = dict[int, _Row](), list[tuple[int, int]](), dict[int, _HKs]()
        with self._db_conn.acquire() as conn:
            if recs := sq.query_dicts(conn, sql, ps):
                dids = [as_int(r["doc_id"]) for r in recs]
                dm, its = self._dmap(conn, dids), list(enumerate(dids))
                rm = {i: [r] for i, r in enumerate(recs)}
                hyd = self._hyd_keys(conn, its, dm, rm, locale, rf)
        hits = [_hit(d, 0.0, 1, hyd.get(i, []), None, locale) for i, di in its if (d := dm.get(di))]
        v1 = (None, locale, sec, channel, include_history, None)
        v2 = ("newest", None, 0, 1, len(hits), hits)
        return pack(m.SearchResponse, *v1, *v2)

    def find_excel_matching_keys(
        self,
        filename: str,
        query_text: str,
        *,
        channel: Channel = "REL",
        locale: Locale = "CHS",
        secondary_locale: _OptLoc = None,
        max_docs: int = 1_000,
    ) -> tuple[dict[str, float], bool]:
        sec = self._val_cl(channel, locale, secondary_locale)
        if not (cleaned := query_text.strip()):
            return {}, False
        mx = tok.MAX_SEARCH_QUERY_CHARS
        sq.reject(len(cleaned) > mx, f"query cannot exceed {mx} characters")
        if not (norm := ct.normalize_excel_name(filename)):
            return {}, False
        dsc, cap, fz = dict[int, float](), False, m.FuzzyQuery(text=cleaned)
        rf = ResolvedTextFilter(channel, text_sources=("TextMap",), excel_filename=norm)
        for loc in (locale, sec) if sec else (locale,):
            srch = (idx := self._idx(loc)).searcher()
            res = _tv(srch, tq.build_search_query(idx, fz, rf, locale=loc), max_docs, 0)
            cap = cap or int(getattr(res, "count", None) or 0) > max_docs
            for sc, d in _ext_hits(srch, res):
                if (sf := float(sc)) > dsc.get(d, float("-inf")):
                    dsc[d] = sf
        if not dsc:
            return {}, cap
        sql = f"""SELECT text_key, doc_id FROM text_records WHERE
text_source = {bm.TEXT_SOURCE_TEXTMAP} AND doc_id IN ({{ph}}) AND in_latest_{channel.lower()} = 1"""
        ksc: dict[str, float] = {}
        with self._db_conn.acquire() as conn:
            for rtk, rdid in iter_chunked(conn, sql, list(dsc)):
                sc, k = dsc.get(as_int(rdid)), str(rtk)
                if sc is not None and sc > ksc.get(k, float("-inf")):
                    ksc[k] = sc
        return ksc, cap
