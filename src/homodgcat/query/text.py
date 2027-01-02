from __future__ import annotations

import re
import sqlite3
import unicodedata as ud
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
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
from homodgcat.core.types import ChangeKind, Channel, Locale, SearchSort, TextScope, TextSource
from homodgcat.core.version import encode_version
from homodgcat.query import _sql as sq
from homodgcat.query import models as m
from homodgcat.query import tantivy_query as tq
from homodgcat.query._sql import ResolvedTextFilter, as_int, conv, convert_rows, iter_chunked, pack
from homodgcat.query.dialogue import fetch_refs_for_keys

_WS_RE = re.compile(
    r"^[ \t\n\r\x0b\x0c\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$"
)
_REC_C = "r.doc_id, r.text_key, r.span_id, r.meta"
_DIST_C = "d.doc_id, d.locale, d.text_source, d.text, d.ruby_json, d.span_id"
_J_CL = """JOIN text_records r ON r.doc_id = cl.new_doc_id AND r.text_key = cl.text_key
AND r.text_source = cl.text_source AND r.locale = cl.locale"""
_DOC_M = (
    f"((r.locale = {bm.LOCALE_CHS} AND {{a}}.doc_id_chs = r.doc_id) "
    f"OR (r.locale = {bm.LOCALE_EN} AND {{a}}.doc_id_en = r.doc_id))"
)
_DESC = frozenset({"relevance", "newest", "alpha_desc", "length_desc"})
_BOTH_LATEST: int = bm.REC_META_IN_LATEST_REL | bm.REC_META_IN_LATEST_BETA
_B_PHASES = (
    f" AND (r.meta & {_BOTH_LATEST}) = {_BOTH_LATEST}",
    f" AND (r.meta & {_BOTH_LATEST}) = {bm.REC_META_IN_LATEST_BETA}",
    f" AND (r.meta & {_BOTH_LATEST}) = {bm.REC_META_IN_LATEST_REL}",
    f" AND (r.meta & {_BOTH_LATEST}) = 0",
)
_R_PHASES = (
    f" AND (r.meta & {bm.REC_META_IN_LATEST_REL}) != 0",
    f" AND (r.meta & {bm.REC_META_IN_LATEST_REL}) = 0",
)
_SRC_RANK = (
    "CASE r.text_source "
    + " ".join(f"WHEN {bm.TEXT_SOURCE_TO_CODE[s]} THEN {r}" for s, r in ct.TEXT_SOURCE_RANK.items())
    + f" ELSE {len(ct.TEXT_SOURCE_RANK)} END"
)
_SUB_EX_SQL = f"""(r.text_source = {bm.TEXT_SOURCE_SUBTITLE} AND EXISTS (
SELECT 1 FROM quest_subtitles qs JOIN quests q ON q.channel = qs.channel
AND q.quest_id = qs.quest_id WHERE qs.channel = ? AND qs.subtitle_key = r.text_key
AND {{dm}} AND {{w}}))"""
_SEC_SQL = """SELECT r.text_key, d.doc_id, d.text, d.ruby_json, r.span_id, r.meta
FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id
WHERE r.text_source = ? AND r.text_key IN ({{ph}}) AND r.locale = ?{extra}"""
_XL_REF_SQL = """SELECT er.text_key, ef.filename, er.first_line_{cs} AS first_line,
MAX(1, er.match_count_{cs}) AS match_count FROM text_excel_refs er
JOIN excel_files ef ON ef.file_id = er.file_id
WHERE er.text_key IN ({{ph}}) AND er.in_{cs} = 1 ORDER BY er.text_key, ef.filename"""
_HIST_SQL = f"""SELECT d.doc_id, d.text, d.ruby_json, d.span_id AS value_span_id, r.span_id, r.meta
FROM text_records r JOIN distinct_texts d ON d.doc_id = r.doc_id
WHERE r.text_source = ? AND r.text_key = ? AND r.locale = ?{{cs}}
ORDER BY (r.meta >> {bm.REC_META_FIRST_SEEN_SEQ_SHIFT}), r.doc_id"""

type _Conn = sqlite3.Connection
type _Row = dict[str, object]
type _DMap = Mapping[int, _Row]
type _Cnts = Mapping[int, int]
type _RF = ResolvedTextFilter
type _Ints = Sequence[int]
type _SecK = tuple[TextSource, str, int]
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


def _pres_sql(rf: _RF) -> tuple[str, list[int]]:
    if rf.scope == "latest":
        return f"(r.meta & {bm.record_meta_in_latest_bit(rf.channel)}) != 0", []
    if rf.scope == "snapshot":
        if not rf.snapshot_span_ids:
            return "0 = 1", []
        return sq.sql_in("r.span_id", len(rf.snapshot_span_ids)), list(rf.snapshot_span_ids)
    return (f"(r.meta & {bm.REC_META_HAS_REL}) != 0", []) if rf.channel == "REL" else ("", [])


def _kord(ch: Channel) -> str:
    rk_s = bm.record_meta_ref_kind_shift(ch)
    return (
        f"((r.meta >> {rk_s}) & {bm.REC_META_REF_KIND_MASK}) DESC, "
        f"(r.meta >> {bm.REC_META_FIRST_SEEN_SEQ_SHIFT}) DESC, r.text_key"
    )


def _fs_sql(col: str, rf: _RF, cls: list[str], ps: list[int | str]) -> None:
    for op, c in ((">=", rf.first_seen_min_seq), ("<=", rf.first_seen_max_seq)):
        if c is not None:
            cls.append(f"{col} {op} ?")
            ps.append(c)


def _resolve_bounds(
    lo_s: str | None, hi_s: str | None, codes: Sequence[int], label: str
) -> tuple[int | None, int | None]:
    lo_c = encode_version(lo_s) if lo_s is not None else None
    hi_c = encode_version(hi_s) if hi_s is not None else None
    if lo_c is not None and hi_c is not None and lo_c > hi_c:
        raise ValueError(f"{label}_min cannot be greater than {label}_max")
    lo_seq = bisect_left(codes, lo_c) if lo_c is not None else None
    hi_seq = (bisect_right(codes, hi_c) - 1) if hi_c is not None else None
    return lo_seq, hi_seq


def _resolve_as_of(
    scope: TextScope, as_of: str | None, ch: Channel, db: SqliteConnectionPool
) -> tuple[int | None, tuple[int, ...]]:
    if scope != "snapshot":
        sq.reject(as_of is not None, "as_of_version can only be used with scope='snapshot'")
        return None, ()
    sq.reject(as_of is None, "as_of_version is required when scope='snapshot'")
    assert as_of is not None
    cleaned = sq.clean_str(as_of, "as_of_version")
    assert cleaned is not None
    seq = db.label_to_seq.get(cleaned)
    if seq is None:
        raise ValueError(f"Unknown version {cleaned!r} for snapshot")
    if ch == "REL" and db.versions[seq].channel != "REL":
        raise ValueError(f"Version {cleaned!r} is not available on the REL channel")
    return seq, db.span_ids_matching(channel=ch, as_of_seq=seq)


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
    req: m.TextFilterBase,
    has_beta: bool,
    db: SqliteConnectionPool,
    vcodes: Sequence[int],
    loc: _OptLoc = None,
) -> _RF:
    ch, ce = sq.validate_channel(req.channel, has_beta=has_beta), sq.check_enum
    scope = ce(req.scope, ct.TEXT_SCOPES, "scope")
    as_of_seq, snap_ids = _resolve_as_of(scope, req.as_of_version, ch, db)
    sec = sq.validate_secondary_locale(req.secondary_locale, loc)
    srcs = tuple(dict.fromkeys(ce(s, ct.TEXT_SOURCES, "text_source") for s in req.text_sources))
    ce(req.first_seen_kind, ("value", "pair"), "first_seen_kind")
    if req.changelog is not None:
        ce(req.changelog, ("added", "modified", "all"), "changelog")
        sq.reject(scope != "latest", "changelog can only be used with scope='latest'")
    fs_min, fs_max = _resolve_bounds(req.first_seen_min, req.first_seen_max, vcodes, "first_seen")
    if req.last_seen_min is not None or req.last_seen_max is not None:
        sq.reject(
            scope not in ("all", "removed"),
            "last_seen filters are only valid when scope is 'all' or 'removed'",
        )
    ls_min, ls_max = _resolve_bounds(req.last_seen_min, req.last_seen_max, vcodes, "last_seen")
    rko = ("excel", "dialogue", "none")
    rks = tuple(dict.fromkeys(ce(r, rko, "ref_kind") for r in req.ref_kinds))
    spk = sq.clean_str(req.speaker_name, "speaker_name")
    conts = (req.collection_id, req.chapter_id, req.activity_id)
    dlg_f = any(v is not None for v in (spk, req.talk_role_id, *conts))
    xfn = ct.normalize_excel_name(req.excel_filename) if req.excel_filename is not None else None
    if req.excel_filename is not None:
        sq.reject(not xfn, "excel_filename cannot be empty")
    if scope in ("snapshot", "removed") and (bool(rks) or req.excel_filename is not None or dlg_f):
        raise ValueError(f"Reference filters are not available when scope is {scope!r}")
    if (dlg_f or "dialogue" in rks) and not db.has_dialogue(ch):
        raise ValueError(f"Dialogue filters are not available on the {ch} channel")
    if req.excel_filename is not None:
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
    return ResolvedTextFilter(
        channel=ch,
        scope=scope,
        as_of_seq=as_of_seq,
        snapshot_span_ids=snap_ids,
        text_sources=srcs,
        first_seen_kind=req.first_seen_kind,
        first_seen_min_seq=fs_min,
        first_seen_max_seq=fs_max,
        last_seen_min_seq=ls_min,
        last_seen_max_seq=ls_max,
        ref_kinds=rks,
        excel_filename=xfn,
        speaker_name=spk,
        talk_role_id=trid,
        collection_id=cid,
        chapter_id=req.chapter_id,
        activity_id=req.activity_id,
        secondary_locale=sec,
    )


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
    pr_sql, pr_ps = _pres_sql(rf)
    if pr_sql:
        cls.append(pr_sql)
        ps.extend(pr_ps)
    if rf.first_seen_kind == "pair":
        _fs_sql(f"(r.meta >> {bm.REC_META_FIRST_SEEN_SEQ_SHIFT})", rf, cls, ps)
    rk_s = bm.record_meta_ref_kind_shift(rf.channel)
    rcol = f"((r.meta >> {rk_s}) & {bm.REC_META_REF_KIND_MASK})"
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
        self._seq_labels = db_conn.seq_to_label
        self._vcodes = tuple(v.code for v in db_conn.versions)
        self._rel_mask = sum(1 << v.seq_idx for v in db_conn.versions if v.channel == "REL")

    def _idx(self, loc: Locale) -> tantivy.Index:
        if (idx := self._indexes.get(loc)) is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed BundleSearcher")
        return idx

    def _seq_label(self, seq: int) -> str:
        return self._seq_labels.get(seq, str(seq)) if seq >= 0 else ""

    def _set_meta(self, r: _Row, ch: Channel, src: TextSource, with_ruby: bool = False) -> None:
        fs_seq, in_rel, in_beta, _, _, _ = bm.unpack_record_meta(as_int(r["meta"]))
        raw_ranges, label = self._db_conn.format_span(as_int(r["span_id"]), ch, src)
        r["pair_first_seen"] = self._seq_label(fs_seq)
        r["version_spans"] = label
        r["span_ranges"] = sq.to_span_ranges(raw_ranges)
        r["in_latest_rel"] = in_rel
        r["in_latest_beta"] = in_beta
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

    def _dmap(self, conn: _Conn, dids: _Ints, ch: Channel) -> dict[int, _Row]:
        if not dids:
            return {}
        sql = f"SELECT {_DIST_C} FROM distinct_texts d WHERE d.doc_id IN ({{ph}})"
        spans = self._db_conn.span_entries
        out: dict[int, _Row] = {}
        for r in sq.chunked_dicts(conn, sql, dids):
            src_code = as_int(r["text_source"])
            src = bm.CODE_TO_TEXT_SOURCE[src_code]
            sid = as_int(r["span_id"])
            sp = spans.get(sid)
            r["locale"] = bm.CODE_TO_LOCALE[as_int(r["locale"])]
            r["text_source"] = src
            if sp is not None:
                raw_ranges = self._db_conn.span_ranges(sid, ch, src_code)
                r["value_first_seen"] = self._seq_label(sp.first_seen_seq)
                r["value_last_seen"] = self._seq_label(sp.last_seen_for(ch))
                r["value_span_ranges"] = sq.to_span_ranges(raw_ranges)
                r["in_latest_rel"] = sp.in_latest_rel(src_code)
                r["in_latest_beta"] = sp.in_latest_beta(src_code)
            else:
                r["value_first_seen"] = ""
                r["value_last_seen"] = ""
                r["value_span_ranges"] = []
                r["in_latest_rel"] = False
                r["in_latest_beta"] = False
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
        use_phases = rf.scope in ("all", "snapshot")
        phs = (_B_PHASES if rf.channel == "BETA" else _R_PHASES) if use_phases else ("",)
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
        self, conn: _Conn, pairs: Sequence[_SecK], sec: Locale, rf: _RF
    ) -> dict[_SecK, m.SecondaryText]:
        if not pairs:
            return {}
        ch, cl_ch = rf.channel, rf.changelog_channel
        latest_bit = bm.record_meta_in_latest_bit(ch)
        if rf.scope == "latest":
            extra = f" AND (r.meta & {latest_bit}) != 0"
        elif ch == "REL":
            extra = f" AND (r.meta & {bm.REC_META_HAS_REL}) != 0"
        else:
            extra = ""
        by_s: dict[TextSource, list[str]] = defaultdict(list)
        uniq_pairs = list(dict.fromkeys(pairs))
        for s, k, _ in uniq_pairs:
            by_s[s].append(k)
        sc, sql = bm.LOCALE_TO_CODE[sec], _SEC_SQL.format(extra=extra)
        cands: dict[tuple[TextSource, str], list[_Row]] = defaultdict(list)
        for s, ks in by_s.items():
            for r in sq.chunked_dicts(conn, sql, ks, (bm.TEXT_SOURCE_TO_CODE[s],), (sc,)):
                cands[(s, str(r["text_key"]))].append(r)
        spans, is_rel = self._db_conn.span_entries, ch == "REL"
        chosen: dict[_SecK, _Row] = {}
        found: dict[TextSource, list[str]] = defaultdict(list)
        v_bit = (1 << rf.as_of_seq) if rf.as_of_seq is not None else 0
        for pk in uniq_pairs:
            src, tk, pri_sid = pk
            if not (cs := cands.get((src, tk))):
                continue
            best: _Row | None = None
            if rf.scope == "latest":
                best = cs[0]
            elif rf.scope == "snapshot":
                ms = [
                    r
                    for r in cs
                    if (sp := spans.get(as_int(r["span_id"]))) is not None and (sp.mask & v_bit)
                ]
                if ms:
                    best = max(
                        ms,
                        key=lambda r: (bool(as_int(r["meta"]) & latest_bit), as_int(r["doc_id"])),
                    )
            else:
                if (pri_sp := spans.get(pri_sid)) is None:
                    continue
                pri_m = pri_sp.mask & self._rel_mask if is_rel else pri_sp.mask
                best_k = (0, False, -1)
                for r in cs:
                    if (sec_sp := spans.get(as_int(r["span_id"]))) is None:
                        continue
                    sec_m = sec_sp.mask & self._rel_mask if is_rel else sec_sp.mask
                    if (ov := (pri_m & sec_m).bit_count()) <= 0:
                        continue
                    cur_k = (ov, bool(as_int(r["meta"]) & latest_bit), as_int(r["doc_id"]))
                    if cur_k > best_k:
                        best_k, best = cur_k, r
            if best is not None:
                chosen[pk] = best
                found[src].append(tk)
        if not chosen:
            return {}
        stits = _rd_titles(conn, found.get("Readable", ()), sec, ch, rf.scope != "latest")
        scl, oids = dict[tuple[TextSource, str], tuple[object, int | None, str]](), list[int]()
        if cl_ch:
            for s, ks in found.items():
                src_c = bm.TEXT_SOURCE_TO_CODE[s]
                for tk, ck, oid, _, dj in sq.fetch_cl_entries(conn, cl_ch, sec, src_c, ks):
                    oi = sq.opt_int(oid)
                    scl[(s, str(tk))] = (ck, oi, str(dj))
                    if ck == "modified" and oi is not None:
                        oids.append(oi)
        ots = sq.fetch_old_texts(conn, oids)
        built: dict[tuple[TextSource, str, int, int], m.SecondaryText] = {}
        out: dict[_SecK, m.SecondaryText] = {}
        for pk, raw_r in chosen.items():
            src, tk, _ = pk
            bk = (src, tk, as_int(raw_r["doc_id"]), as_int(raw_r["span_id"]))
            if (val := built.get(bk)) is None:
                r = dict(raw_r)
                chg: _OptChg = None
                if cr := scl.get((src, tk)):
                    op = ots.get(cr[1]) if cr[1] is not None else None
                    chg = sq.build_hit_change(cr[0], cr[1], str(r["text"]), sec, op, cr[2])
                self._set_meta(r, ch, src, True)
                r["readable_title"] = stits.get(tk) if src == "Readable" else None
                r["change"] = chg
                val = built[bk] = conv(m.SecondaryText, r)
            out[pk] = val
        return out

    def _hyd_keys[K](
        self, conn: _Conn, its: _Its[K], dm: _DMap, rby: _RBy[K], loc: Locale, rf: _RF
    ) -> dict[K, _HKs]:
        latest_bit = bm.record_meta_in_latest_bit(rf.channel)
        allow_d = self._db_conn.has_dialogue(rf.channel)
        rdk, xlk, secp = list[str](), list[str](), list[_SecK]()
        ddocs, sdocs = dict[str, int](), dict[str, int]()
        for ik, did in its:
            if (dist := dm.get(did)) is None:
                continue
            src = cast("TextSource", dist["text_source"])
            for r in rby.get(ik, ()):
                tk = str(r["text_key"])
                inc = bool(as_int(r["meta"]) & latest_bit)
                if src == "Readable":
                    rdk.append(tk)
                elif src == "TextMap" and inc:
                    xlk.append(tk)
                    if allow_d:
                        ddocs[tk] = as_int(r["doc_id"])
                elif src == "Subtitle" and allow_d and inc:
                    sdocs[tk] = as_int(r["doc_id"])
                if rf.secondary_locale:
                    secp.append((src, tk, as_int(r["span_id"])))
        rdt = _rd_titles(conn, rdk, loc, rf.channel, rf.scope != "latest")
        xlr: dict[str, list[m.ExcelRef]] = defaultdict(list)
        if xlk:
            for row in sq.chunked_dicts(conn, _XL_REF_SQL.format(cs=rf.channel.lower()), xlk):
                xlr[str(row["text_key"])].append(conv(m.ExcelRef, row))
        sec_l = rf.secondary_locale
        secm = self._hyd_sec(conn, secp, sec_l, rf) if secp and sec_l else {}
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
                inc = bool(as_int(r["meta"]) & latest_bit)
                tk, sid = str(r["text_key"]), as_int(r["span_id"])
                self._set_meta(r, rf.channel, src)
                r["readable_title"] = rdt.get(tk) if src == "Readable" else None
                r["excel_refs"] = [*xlr[tk]] if is_tm and inc else []
                r["secondary"] = secm.get((src, tk, sid)) if sec_l else None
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
            dm = self._dmap(conn, dids, rf.channel)
            pgs = self._fetch_pages(conn, dids, rf, req.key_limit)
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
        nhf = replace(rf, scope="latest", changelog_channel=ch, changelog_kind="modified")
        rw, rp = _rec_filter_sql(nhf, False)
        sql = f"""SELECT {_REC_C} FROM changelog_entries cl {_J_CL} WHERE cl.channel = ?
AND cl.locale = ? AND cl.change_kind = 'modified' AND cl.new_doc_id = ? AND cl.old_doc_id = ?{rw}
ORDER BY {_kord(ch)} LIMIT ?"""
        klim, lc = (-1 if req.key_limit is None else req.key_limit), bm.LOCALE_TO_CODE[req.locale]
        pairs = list(dict.fromkeys((g.old_doc_id, g.new_doc_id) for g in grps))
        with self._db_conn.acquire() as conn:
            dm = self._dmap(conn, [d for g in grps for d in (g.new_doc_id, g.old_doc_id)], ch)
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
        qobj = tq.build_search_query(
            idx, req.query, rf, self._db_conn, locale=req.locale, cl_tok=stok
        )
        spk = rf.speaker_ids is not None or rf.talk_role_id is not None
        cont = any(v is not None for v in (rf.collection_id, rf.chapter_id, rf.activity_id))
        has_fs = rf.first_seen_min_seq is not None or rf.first_seen_max_seq is not None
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
            nq = tq.build_search_query(
                idx, req.query, rf, self._db_conn, locale=req.locale, cl_tok=tk_
            )
            oq = tq.build_old_changelog_query(idx, req.query, rf, locale=req.locale)
            nsc = {d: float(s) for s, d in _all_hits(srch, nq)}
            osc = {d: float(s) for s, d in _all_hits(srch, oq)}
            if not nsc and not osc:
                return []
        rw, rp = _rec_filter_sql(replace(rf, scope="latest"), False)
        cls = [
            "cl.channel = ? AND cl.locale = ?",
            "cl.change_kind = 'modified' AND cl.old_doc_id IS NOT NULL",
        ]
        ps: list[int | str] = [rf.channel, bm.LOCALE_TO_CODE[req.locale]]
        if 1 <= len(rf.text_sources) < 3:
            cls.append(sq.sql_in("d.text_source", len(rf.text_sources)))
            ps.extend(bm.TEXT_SOURCE_TO_CODE[s] for s in rf.text_sources)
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
        sql = f"""SELECT cl.old_doc_id, cl.new_doc_id, MIN(cl.diff_json), COUNT(*), MIN(d.span_id)
FROM changelog_entries cl JOIN distinct_texts d ON d.doc_id = cl.new_doc_id {_J_CL}
WHERE {" AND ".join(cls)}{rw} GROUP BY cl.old_doc_id, cl.new_doc_id"""
        with self._db_conn.acquire() as conn:
            rows = conn.execute(sql, [*ps, *rp]).fetchall()
        spans = self._db_conn.span_entries
        v_mn = rf.first_seen_min_seq if rf.first_seen_kind == "value" else None
        v_mx = rf.first_seen_max_seq if rf.first_seen_kind == "value" else None
        grps: list[tuple[int, int, str, int]] = []
        for ro, rn, dj, c, sid in rows:
            oid_, nid_ = as_int(ro), as_int(rn)
            if py_f and nid_ not in nsc and oid_ not in osc:
                continue
            if v_mn is not None or v_mx is not None:
                sp = spans.get(as_int(sid))
                if sp is None:
                    continue
                if v_mn is not None and sp.first_seen_seq < v_mn:
                    continue
                if v_mx is not None and sp.first_seen_seq > v_mx:
                    continue
            grps.append((oid_, nid_, str(dj), as_int(c)))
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
        rf = _val_filters(req, self._has_beta, self._db_conn, self._vcodes, req.locale)
        empty_q = req.query is None
        if req.sort is not None:
            sq.check_enum(req.sort, tq.SORT_SPECS, "sort")
        if req.sort == "relevance" and empty_q:
            raise ValueError("sort='relevance' requires a non-empty query")
        self._idx(req.locale)
        sort: SearchSort = ("newest" if empty_q else "relevance") if req.sort is None else req.sort
        bv = (
            req.query,
            req.locale,
            rf.secondary_locale,
            req.channel,
            rf.scope,
            req.as_of_version.strip() if req.as_of_version is not None else None,
        )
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
        rf = _val_filters(req, self._has_beta, self._db_conn, self._vcodes, req.locale)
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
            dm = self._dmap(conn, [did], rf.channel)
            if (dist := dm.get(did)) is None:
                return empty
            dloc = cast("Locale", dist["locale"])
            if req.locale is None:
                sq.validate_secondary_locale(rf.secondary_locale, dloc)
            sp = self._db_conn.span_entries.get(as_int(dist["span_id"]))
            if sp is None:
                return empty
            src_code = bm.TEXT_SOURCE_TO_CODE[cast("TextSource", dist["text_source"])]
            if rf.channel == "REL" and not sp.has_rel:
                return empty
            if rf.scope == "removed" and sp.in_latest(rf.channel, src_code):
                return empty
            if rf.scope == "snapshot" and (rf.as_of_seq is None or not sp.has_seq(rf.as_of_seq)):
                return empty
            mn, mx = rf.first_seen_min_seq, rf.first_seen_max_seq
            fs_bad = rf.first_seen_kind == "value" and (
                (mn is not None and sp.first_seen_seq < mn)
                or (mx is not None and sp.first_seen_seq > mx)
            )
            ls_seq = sp.last_seen_for(rf.channel)
            lmn, lmx = rf.last_seen_min_seq, rf.last_seen_max_seq
            ls_bad = (lmn is not None and ls_seq < lmn) or (lmx is not None and ls_seq > lmx)
            bad_s = rf.text_sources and dist["text_source"] not in rf.text_sources
            if (req.locale and req.locale != dloc) or bad_s or fs_bad or ls_bad:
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
        cs = f" AND (r.meta & {bm.REC_META_HAS_REL}) != 0" if ch == "REL" else ""
        sql = _HIST_SQL.format(cs=cs)
        rows = sq.query_dicts(conn, sql, (bm.TEXT_SOURCE_TO_CODE[src], tk, bm.LOCALE_TO_CODE[loc]))
        spans = self._db_conn.span_entries
        prev: str | None = None
        for r in rows:
            txt = str(r["text"])
            self._set_meta(r, ch, src, True)
            vsid = as_int(r["value_span_id"])
            vsp = spans.get(vsid)
            r["value_first_seen"] = self._seq_label(vsp.first_seen_seq) if vsp is not None else None
            r["value_span_ranges"] = sq.to_span_ranges(self._db_conn.span_ranges(vsid, ch, src))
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
        scope: TextScope = "latest",
        as_of_version: str | None = None,
        secondary_locale: _OptLoc = None,
    ) -> m.SearchResponse:
        sec = self._val_cl(channel, locale, secondary_locale)
        sq.check_enum(scope, ct.TEXT_SCOPES, "scope")
        as_of_seq, snap_ids = _resolve_as_of(scope, as_of_version, channel, self._db_conn)
        if text_source is not None:
            sq.check_enum(text_source, ct.TEXT_SOURCES, "text_source")
        tk = sq.clean_str(text_key, "text_key") or ""
        srcs: tuple[TextSource, ...] = ct.TEXT_SOURCES if text_source is None else (text_source,)
        if scope == "latest":
            pres = f" AND (r.meta & {bm.record_meta_in_latest_bit(channel)}) != 0"
        elif channel == "REL":
            pres = f" AND (r.meta & {bm.REC_META_HAS_REL}) != 0"
        else:
            pres = ""
        bpfx = f"((r.meta & {bm.REC_META_IN_LATEST_BETA}) != 0) DESC, " if channel == "BETA" else ""
        sql = f"""SELECT {_REC_C} FROM text_records r WHERE {sq.sql_in("r.text_source", len(srcs))}
AND r.text_key = ? AND r.locale = ?{pres} ORDER BY {bpfx}
((r.meta & {bm.REC_META_IN_LATEST_REL}) != 0) DESC,
(r.meta >> {bm.REC_META_FIRST_SEEN_SEQ_SHIFT}) DESC, {_SRC_RANK}, r.doc_id DESC"""
        rf = ResolvedTextFilter(
            channel=channel,
            scope=scope,
            as_of_seq=as_of_seq,
            snapshot_span_ids=snap_ids,
            text_sources=srcs,
            secondary_locale=sec,
        )
        scodes = [bm.TEXT_SOURCE_TO_CODE[s] for s in srcs]
        ps: list[object] = [*scodes, tk, bm.LOCALE_TO_CODE[locale]]
        dm, its, hyd = dict[int, _Row](), list[tuple[int, int]](), dict[int, _HKs]()
        with self._db_conn.acquire() as conn:
            recs = sq.query_dicts(conn, sql, ps)
            if scope == "snapshot" and as_of_seq is not None:
                spans = self._db_conn.span_entries
                recs = [
                    r
                    for r in recs
                    if (sp := spans.get(as_int(r["span_id"]))) is not None and sp.has_seq(as_of_seq)
                ]
            if recs:
                dids = [as_int(r["doc_id"]) for r in recs]
                dm = self._dmap(conn, dids, channel)
                if scope == "removed":
                    lkey = "in_latest_beta" if channel == "BETA" else "in_latest_rel"
                    recs = [
                        r
                        for r in recs
                        if (d := dm.get(as_int(r["doc_id"]))) is not None and not bool(d[lkey])
                    ]
                if recs:
                    its = [(i, as_int(r["doc_id"])) for i, r in enumerate(recs)]
                    rm = {i: [r] for i, r in enumerate(recs)}
                    hyd = self._hyd_keys(conn, its, dm, rm, locale, rf)
        hits = [_hit(d, 0.0, 1, hyd.get(i, []), None, locale) for i, di in its if (d := dm.get(di))]
        as_of_clean = as_of_version.strip() if as_of_version is not None else None
        v1 = (None, locale, sec, channel, scope, as_of_clean, None)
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
            q = tq.build_search_query(idx, fz, rf, self._db_conn, locale=loc)
            res = _tv(srch, q, max_docs, 0)
            cap = cap or int(getattr(res, "count", None) or 0) > max_docs
            for sc, d in _ext_hits(srch, res):
                if (sf := float(sc)) > dsc.get(d, float("-inf")):
                    dsc[d] = sf
        if not dsc:
            return {}, cap
        lbit = bm.record_meta_in_latest_bit(channel)
        sql = f"""SELECT text_key, doc_id FROM text_records WHERE
text_source = {bm.TEXT_SOURCE_TEXTMAP} AND doc_id IN ({{ph}}) AND (meta & {lbit}) != 0"""
        ksc: dict[str, float] = {}
        with self._db_conn.acquire() as conn:
            for rtk, rdid in iter_chunked(conn, sql, list(dsc)):
                sc, k = dsc.get(as_int(rdid)), str(rtk)
                if sc is not None and sc > ksc.get(k, float("-inf")):
                    ksc[k] = sc
        return ksc, cap
