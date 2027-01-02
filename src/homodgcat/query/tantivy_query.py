from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Literal

import tantivy
from tantivy import Filter, Occur, Order, Query, Schema

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.core import tokenize as tok
from homodgcat.core import types as ct
from homodgcat.core.tokenize import parse_fuzzy_query, tokenize_stem_input
from homodgcat.core.types import Channel, Locale, SearchSort, TextSource
from homodgcat.query._sql import ResolvedTextFilter
from homodgcat.query.models import ExactExpr, ExactOr, ExactQuery, ExactTerm, TextQuery

SEG_RE = re.compile(r"[^\W_]+")
POSS_RE = re.compile(r"(?<=[^\W_])['\u2019]s(?=$|[\W_])", re.IGNORECASE)
_RUBY_SCALE, _EXACT_BM25, _STRONG_BM25, _TIE_BM25 = 1.1, 0.5, 0.3, 0.05
CHS_HAMMING1_MIN_LEN, CHS_HAMMING1_MAX_LEN = 4, 8
_b = tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple()).filter(Filter.remove_long(40))
_EN_STEM = _b.filter(Filter.lowercase()).filter(Filter.stemmer("english")).build()
SORT_SPECS: dict[SearchSort, tuple[str | None, Order | None]] = {
    "relevance": (None, None),
    "newest": ("browse_newest_key", Order.Desc),
    "oldest": ("browse_oldest_key", Order.Asc),
    "alpha_asc": ("alpha_rank", Order.Asc),
    "alpha_desc": ("alpha_rank", Order.Desc),
    "length_asc": ("length_sort_key", Order.Asc),
    "length_desc": ("length_sort_key", Order.Desc),
}
_CHS_LIT = {
    "sub": tok.literal_unigram_tokens,
    "prefix": tok.literal_unigram_starts_with_tokens,
    "exact": tok.literal_unigram_exact_tokens,
}

type _Mode = Literal["sub", "prefix", "exact"]
type _Phr = str | tuple[int, str]
type _LitSpec = tuple[_Mode, tuple[float, float], bool]
_SUB_SPEC: _LitSpec = ("sub", (1_050.0, 1_000.0), False)
_ALT_SPEC: _LitSpec = ("sub", (840.0, 800.0), False)
_EX_SPEC: _LitSpec = ("exact", (10_500.0, 10_000.0), True)
_PFX_FL = (6_300.0, 6_000.0)
_EX_TIERS: tuple[_LitSpec, ...] = (_EX_SPEC, ("prefix", _PFX_FL, False), _SUB_SPEC)


def _zm(q: Query) -> tuple[Occur, Query]:
    return (Occur.Must, Query.const_score_query(q, 0.0))


def _comb(qs: Sequence[Query], occ: Occur = Occur.Should) -> Query:
    if not qs:
        return Query.empty_query()
    return qs[0] if len(qs) == 1 else Query.boolean_query([(occ, q) for q in qs])


def _pot(s: Schema, fld: str, ts: Sequence[_Phr], slop: int = 0) -> Query:
    if not ts:
        return Query.empty_query()
    if len(ts) == 1:
        return Query.term_query(s, fld, ts[0][1] if isinstance(ts[0], tuple) else ts[0])
    return Query.phrase_query(s, fld, list(ts), slop=slop)


def _dmax(qs: list[Query]) -> Query | None:
    return None if not qs else (qs[0] if len(qs) == 1 else Query.disjunction_max_query(qs, 0.0))


def _floored(q: Query, fl: float, boost: float = 1.0) -> Query:
    sc = q if boost == 1.0 else Query.boost_query(q, boost)
    if fl <= 0.0:
        return sc
    fq = Query.const_score_query(Query.all_query(), fl)
    return Query.boolean_query([(Occur.Must, sc), (Occur.Should, fq)])


def _tier(out: list[Query], bq: Query, rq: Query, rfl: float, bfl: float, boost: float) -> None:
    out.extend((_floored(rq, rfl, boost * _RUBY_SCALE), _floored(bq, bfl, boost)))


def en_stem_word(word: str) -> str:
    return ts[0] if (ts := _EN_STEM.analyze(word)) else ""


def unquoted_lit_variants(term: str, loc: Locale) -> tuple[list[str], list[str]]:
    pri = [term, term.replace("\u2019", "'")] if "\u2019" in term else [term]
    segs = SEG_RE.findall(term)
    if len(segs) == 1 and segs[0] != term:
        return pri, [segs[0]]
    if loc == "EN" and len(segs) >= 2 and all(len(x) >= 2 for x in segs):
        return pri, ["".join(segs)]
    return pri, []


def _lit_q(
    s: Schema, pfx: str, txt: str, loc: Locale, mode: _Mode = "sub", cs: bool = False
) -> tuple[Query, int] | None:
    if loc == "CHS":
        ts = _CHS_LIT[mode](txt)
        return (_pot(s, f"{pfx}lit_uni", ts), len(ts)) if ts else None
    sfx = "_cs" if cs else ""
    if mode == "sub":
        if bi := tok.literal_bigram_tokens(txt, case_sensitive=cs):
            return _pot(s, f"{pfx}lit_bi{sfx}", bi), len(bi)
        uni = tok.literal_unigram_tokens(txt, case_sensitive=cs)
        return (Query.term_query(s, f"{pfx}lit_uni{sfx}", uni[0]), 1) if len(uni) == 1 else None
    fn = tok.literal_starts_with_tokens if mode == "prefix" else tok.literal_exact_tokens
    ts = fn(txt, case_sensitive=cs)
    return (_pot(s, f"{pfx}lit_bi{sfx}", ts), len(ts)) if ts else None


def _lit_bs(
    s: Schema, txt: str, sc: float, loc: Locale, spec: _LitSpec = _SUB_SPEC, cs: bool = False
) -> list[Query]:
    mode, fls, const = spec
    out: list[Query] = []
    for pfx, fl, w in (("ruby_", fls[0], _RUBY_SCALE), ("", fls[1], 1.0)):
        if (r := _lit_q(s, pfx, txt, loc, mode, cs)) is None:
            continue
        q = Query.const_score_query(r[0], sc * fl)
        out.append(q if const else _floored(r[0], sc * fl, (sc * _EXACT_BM25 * w) / r[1]))
    return out


def _unquoted_bs(s: Schema, term: str, n: int, loc: Locale) -> list[Query]:
    pri, alt = unquoted_lit_variants(term, loc)
    out = [q for t in pri for q in _lit_bs(s, t, 1.0 / n, loc)]
    return out + [q for t in alt for q in _lit_bs(s, t, 1.0 / n, loc, _ALT_SPEC)]


def _chs_fuzzy(s: Schema, term: str, n: int) -> Query | None:
    bs = _unquoted_bs(s, term, n, "CHS")
    if not tok.has_cjk(term):
        return _dmax(bs)
    uni, bi = tok.tokenize_unigram(term), tok.tokenize_bigram(term)

    def _partial(ts: Sequence[str], bfl: float, span: float, phr: bool = False) -> None:
        u = span / (n * len(ts))
        b = (0.35 * u) / (len(ts) * (200.0 if phr else 100.0))
        specs = (("ruby_lit_uni", bfl / n + 0.35 * u, _RUBY_SCALE), ("lit_uni", bfl / n, 1.0))
        for fld, fl, sc in specs:
            sub = [_pot(s, fld, list(t)) if phr else Query.term_query(s, fld, t) for t in ts]
            uq = _comb([Query.const_score_query(q, u) for q in sub])
            cs = [(Occur.Must, uq), (Occur.Should, Query.boost_query(_comb(sub), b * sc))]
            if fl > 0.0:
                cs.append((Occur.Should, Query.const_score_query(uq, fl)))
            bs.append(Query.boolean_query(cs))

    def _ham1(fld: str) -> Query | None:
        qs: list[Query] = []
        for d in range(len(uni)):
            kept: list[_Phr] = [(i - (d == 0), c) for i, c in enumerate(uni) if i != d]
            if len({c for i, c in enumerate(uni) if i != d}) >= 2:
                qs.append(Query.phrase_query(s, fld, kept, slop=0))
        return _dmax(qs)

    if len(uni) >= 2:
        if len(set(uni)) >= 2:
            bq, rq = _pot(s, "lit_uni", uni, 2), _pot(s, "ruby_lit_uni", uni, 2)
            _tier(bs, bq, rq, 380.0 / n, 350.0 / n, _STRONG_BM25 / (n * len(uni)))
            if CHS_HAMMING1_MIN_LEN <= len(uni) <= CHS_HAMMING1_MAX_LEN:
                bh, rh = _ham1("lit_uni"), _ham1("ruby_lit_uni")
                if bh is not None and rh is not None:
                    _tier(bs, bh, rh, 230.0 / n, 200.0 / n, _STRONG_BM25 / (n * (len(uni) - 1)))
        if ubi := list(dict.fromkeys(bi)):
            _partial(ubi, 50.0, 100.0, True)
    if 2 <= len(uni) <= 6 and (na := [c for c in dict.fromkeys(uni) if not c.isascii()]):
        _partial(na, 0.0, 30.0)
    return _dmax(bs)


def _en_fuzzy(idx: tantivy.Index, s: Schema, term: str, n: int) -> Query | None:
    bs, stripped = _unquoted_bs(s, term, n, "EN"), POSS_RE.sub("", term)
    sin = tokenize_stem_input(stripped)
    if not (ws := list(dict.fromkeys(sin.split())) if sin else []):
        return _dmax(bs)
    wb = _STRONG_BM25 / (n * len(ws))

    def _sq(fld: str, fz: bool) -> Query:
        qs: list[Query] = []
        for w in ws:
            q = idx.parse_query_lenient(w, [fld])[0]
            if fz and len(st := en_stem_word(w)) >= 4:
                fq = Query.fuzzy_term_query(
                    s, fld, st, distance=1, transposition_cost_one=True, prefix=True
                )
                q = _dmax([q, fq]) or q
            qs.append(q)
        return _comb(qs, Occur.Must)

    _tier(bs, _sq("value_stem", False), _sq("ruby_stem", False), 530.0 / n, 500.0 / n, wb)
    if any(len(en_stem_word(w)) >= 4 for w in ws):
        ubi = list(dict.fromkeys(tok.tokenize_bigram(stripped)))
        r_sp = ("ruby_stem", "ruby_lit_bi", 380.0 / n, _RUBY_SCALE)
        for sf, bf, fl, sc in (r_sp, ("value_stem", "lit_bi", 350.0 / n, 1.0)):
            fq = Query.const_score_query(Query.all_query(), fl)
            cs = [(Occur.Must, Query.boost_query(_sq(sf, True), wb * sc)), (Occur.Should, fq)]
            if ubi:
                tq = _comb([Query.term_query(s, bf, b) for b in ubi])
                cs.append((Occur.Should, Query.boost_query(tq, (_TIE_BM25 * sc) / (n * len(ubi)))))
            bs.append(Query.boolean_query(cs))
    return _dmax(bs)


def _compile_exact(s: Schema, q: ExactQuery, loc: Locale) -> Query:
    cs = q.case_sensitive
    if cs and loc == "CHS":
        raise ValueError("case_sensitive=True is only supported for locale='EN'")

    def _leaves(e: ExactExpr) -> int:
        if isinstance(e, ExactTerm):
            return 1
        ls = (_leaves(c) for c in e.clauses)
        return max(ls) if isinstance(e, ExactOr) else sum(ls)

    def _go(node: ExactExpr, b: float | None) -> Query:
        if isinstance(node, ExactTerm):
            if b is None:
                qs = [r[0] for p in ("", "ruby_") if (r := _lit_q(s, p, node.text, loc, "sub", cs))]
                return _comb(qs)
            bs = [q_ for sp in _EX_TIERS for q_ in _lit_bs(s, node.text, b, loc, sp, cs)]
            return _dmax(bs) or Query.empty_query()
        if isinstance(node, ExactOr):
            obs = [_go(c, b) for c in node.clauses]
            return _comb(obs) if b is None else (_dmax(obs) or Query.empty_query())
        if b is None:
            cls = [(Occur.Must, _go(c, None)) for c in node.clauses]
        else:
            ws = [_leaves(c) for c in node.clauses]
            if (tot := sum(ws)) <= 0:
                return Query.empty_query()
            cls = [(Occur.Must, _go(c, b * w / tot)) for c, w in zip(node.clauses, ws, strict=True)]
        ex = ((Occur.MustNot, Query.const_score_query(_go(e, None), 0.0)) for e in node.exclude)
        cls.extend(ex)
        if not cls:
            return Query.empty_query()
        return cls[0][1] if len(cls) == 1 and cls[0][0] == Occur.Must else Query.boolean_query(cls)

    return _go(q.expr, 1.0)


def _text_q(idx: tantivy.Index, q: TextQuery | None, loc: Locale) -> Query:
    if q is None:
        return Query.all_query()
    s = idx.schema
    if isinstance(q, ExactQuery):
        return _compile_exact(s, q, loc)
    raw = parse_fuzzy_query(q.text)
    if not (parts := [p for p in raw if p.quoted or tok.tokenize_unigram(p.text)]):
        return Query.empty_query()
    n, tqs = len(parts), list[Query]()
    for p in parts:
        if p.quoted:
            tq: Query | None = _dmax(_lit_bs(s, p.text, 1.0 / n, loc)) or Query.empty_query()
        else:
            tq = _chs_fuzzy(s, p.text, n) if loc == "CHS" else _en_fuzzy(idx, s, p.text, n)
        if tq is not None:
            tqs.append(tq)
    if not tqs:
        return Query.empty_query()
    core = _comb(tqs, Occur.Must if q.operator == "and" else Occur.Should)
    joined = " ".join(p.text for p in parts)
    pc = [parts[0].text] if n == 1 else [joined]
    if n > 1 and loc == "CHS" and (adj := "".join(p.text for p in parts)) != joined:
        pc.append(adj)
    rs = q.text.strip()
    hc = [rs] if len(parts) < len(raw) and '"' not in rs else pc
    sc = list(dict.fromkeys([*pc, rs])) if hc is not pc else pc

    def _apos(cs: Sequence[str]) -> list[str]:
        return list(dict.fromkeys(v for c in cs for v in (c, c.replace("\u2019", "'"))))

    hc_e = _apos(hc)
    sc_e = hc_e if sc is hc else _apos(sc)
    specs: tuple[tuple[Sequence[str], _LitSpec], ...] = (
        (hc_e, _EX_SPEC),
        (sc_e, ("prefix", _PFX_FL, True)),
        (sc_e if n >= 2 else (), ("sub", (2_650.0, 2_500.0), True)),
    )
    bon = _dmax([b for cands, sp in specs for c in cands for b in _lit_bs(s, c, 1.0, loc, sp)])
    return core if bon is None else Query.boolean_query([(Occur.Must, core), (Occur.Should, bon)])


def _tset(s: Schema, fld: str, vs: Sequence[str]) -> tuple[Occur, Query]:
    return _zm(_comb([Query.term_query(s, fld, v) for v in vs]))


def _src_grouped_span_clause(
    s: Schema,
    fld: str,
    rf: ResolvedTextFilter,
    db: SqliteConnectionPool,
    ids_for_src: Callable[[TextSource], tuple[int, ...]],
) -> tuple[tuple[Occur, Query], bool] | None:
    groups = db.source_latest_groups(rf.channel, rf.text_sources)
    if len(groups) == 1:
        ids = ids_for_src(groups[0][1][0])
        if not ids:
            return None
        return _zm(Query.term_set_query(s, fld, list(ids))), False
    by_ids: dict[tuple[int, ...], list[TextSource]] = {}
    for _, gsrcs in groups:
        if ids := ids_for_src(gsrcs[0]):
            by_ids.setdefault(ids, []).extend(gsrcs)
    if not by_ids:
        return None
    if len(by_ids) == 1:
        only_ids, only_srcs = next(iter(by_ids.items()))
        req_srcs = rf.text_sources or ct.TEXT_SOURCES
        if set(only_srcs) == set(req_srcs):
            return _zm(Query.term_set_query(s, fld, list(only_ids))), False
        src_q = _comb([Query.term_query(s, "text_source", x) for x in only_srcs])
        sp_q = Query.term_set_query(s, fld, list(only_ids))
        return _zm(Query.boolean_query([(Occur.Must, src_q), (Occur.Must, sp_q)])), True
    branches: list[Query] = []
    for ids, gsrcs in by_ids.items():
        src_q = _comb([Query.term_query(s, "text_source", x) for x in gsrcs])
        sp_q = Query.term_set_query(s, fld, list(ids))
        branches.append(Query.boolean_query([(Occur.Must, src_q), (Occur.Must, sp_q)]))
    return _zm(_comb(branches, Occur.Should)), True


def build_search_query(
    idx: tantivy.Index,
    q: TextQuery | None,
    rf: ResolvedTextFilter,
    db: SqliteConnectionPool,
    *,
    locale: Locale,
    cl_tok: str | None = None,
) -> Query:
    s, bq, is_b = idx.schema, _text_q(idx, q, locale), rf.channel == "BETA"
    ch = "beta" if is_b else "rel"
    cls: list[tuple[Occur, Query]] = []
    src_folded = False
    has_fs = rf.first_seen_min_seq is not None or rf.first_seen_max_seq is not None
    has_ls = rf.last_seen_min_seq is not None or rf.last_seen_max_seq is not None
    is_pair_fs = rf.first_seen_kind != "value"
    val_fs_min = None if is_pair_fs else rf.first_seen_min_seq
    val_fs_max = None if is_pair_fs else rf.first_seen_max_seq

    if rf.scope == "latest":
        cls.append(_zm(Query.term_query(s, "scopes", f"latest_{ch}")))
        if has_fs:
            if not is_pair_fs:
                v_ids = db.span_ids_matching(
                    channel=rf.channel,
                    require_in_latest=True,
                    first_seen_min_seq=val_fs_min,
                    first_seen_max_seq=val_fs_max,
                )
                if not v_ids:
                    return Query.empty_query()
                cls.append(_zm(Query.term_set_query(s, "span_id", list(v_ids))))
            else:
                res = _src_grouped_span_clause(
                    s,
                    "record_span_ids",
                    rf,
                    db,
                    lambda src: db.span_ids_matching(
                        channel=rf.channel,
                        text_source=src,
                        require_in_latest=True,
                        first_seen_min_seq=rf.first_seen_min_seq,
                        first_seen_max_seq=rf.first_seen_max_seq,
                    ),
                )
                if res is None:
                    return Query.empty_query()
                cls.append(res[0])
                src_folded = res[1]
    elif rf.scope == "all":
        if not is_b:
            cls.append(_zm(Query.term_query(s, "scopes", "has_rel")))
        if (has_fs and not is_pair_fs) or has_ls:
            v_ids = db.span_ids_matching(
                channel=rf.channel,
                first_seen_min_seq=val_fs_min,
                first_seen_max_seq=val_fs_max,
                last_seen_min_seq=rf.last_seen_min_seq,
                last_seen_max_seq=rf.last_seen_max_seq,
            )
            if not v_ids:
                return Query.empty_query()
            cls.append(_zm(Query.term_set_query(s, "span_id", list(v_ids))))
        if has_fs and is_pair_fs:
            p_ids = db.span_ids_matching(
                channel=rf.channel,
                first_seen_min_seq=rf.first_seen_min_seq,
                first_seen_max_seq=rf.first_seen_max_seq,
            )
            if not p_ids:
                return Query.empty_query()
            cls.append(_zm(Query.term_set_query(s, "record_span_ids", list(p_ids))))
    elif rf.scope == "removed":
        res = _src_grouped_span_clause(
            s,
            "span_id",
            rf,
            db,
            lambda src: db.span_ids_matching(
                channel=rf.channel,
                text_source=src,
                exclude_in_latest=True,
                first_seen_min_seq=val_fs_min,
                first_seen_max_seq=val_fs_max,
                last_seen_min_seq=rf.last_seen_min_seq,
                last_seen_max_seq=rf.last_seen_max_seq,
            ),
        )
        if res is None:
            return Query.empty_query()
        cls.append(res[0])
        src_folded = res[1]
        if has_fs and is_pair_fs:
            p_ids = db.span_ids_matching(
                channel=rf.channel,
                first_seen_min_seq=rf.first_seen_min_seq,
                first_seen_max_seq=rf.first_seen_max_seq,
            )
            if not p_ids:
                return Query.empty_query()
            cls.append(_zm(Query.term_set_query(s, "record_span_ids", list(p_ids))))
    elif has_fs and is_pair_fs:
        p_ids = db.span_ids_matching(
            channel=rf.channel,
            as_of_seq=rf.as_of_seq,
            first_seen_min_seq=rf.first_seen_min_seq,
            first_seen_max_seq=rf.first_seen_max_seq,
        )
        if not p_ids:
            return Query.empty_query()
        cls.append(_zm(Query.term_set_query(s, "record_span_ids", list(p_ids))))
    else:
        v_ids = db.span_ids_matching(
            channel=rf.channel,
            as_of_seq=rf.as_of_seq,
            first_seen_min_seq=val_fs_min,
            first_seen_max_seq=val_fs_max,
        )
        if not v_ids:
            return Query.empty_query()
        cls.append(_zm(Query.term_set_query(s, "span_id", list(v_ids))))

    flds = ("excel", "talk_role", "collection", "chapter", "activity")
    vals = (rf.excel_filename, rf.talk_role_id, rf.collection_id, rf.chapter_id, rf.activity_id)
    terms = [("changelog_scopes", cl_tok)] if cl_tok is not None else []
    terms.extend(
        (f"{f}_scopes", f"{ch}:{v}") for f, v in zip(flds, vals, strict=True) if v is not None
    )
    cls.extend(_zm(Query.term_query(s, f, v)) for f, v in terms)
    if rf.speaker_ids is not None:
        cls.append(_tset(s, "speaker_scopes", [f"{ch}:{i}" for i in rf.speaker_ids]))
    if not src_folded and 1 <= len(u := list(dict.fromkeys(rf.text_sources))) < 3:
        cls.append(_tset(s, "text_source", u))
    if rf.ref_kinds:
        cls.append(_tset(s, "ref_scopes", [f"{ch}:{rk}" for rk in rf.ref_kinds]))
    if not cls:
        return bq
    return Query.boolean_query(cls) if q is None else Query.boolean_query([(Occur.Must, bq), *cls])


def build_old_changelog_query(
    idx: tantivy.Index, query: TextQuery | None, rf: ResolvedTextFilter, *, locale: Locale
) -> Query:
    tq = Query.term_query(idx.schema, "changelog_scopes", f"{rf.channel.lower()}:modified_old")
    cls = [(Occur.Must, _text_q(idx, query, locale)), _zm(tq)]
    if 1 <= len(u := list(dict.fromkeys(rf.text_sources))) < 3:
        cls.append(_tset(idx.schema, "text_source", u))
    return Query.boolean_query(cls)


def build_changelog_scope_query(schema: Schema, *, channel: Channel, scope: str) -> Query:
    return Query.term_query(schema, "changelog_scopes", f"{channel.lower()}:{scope}")
