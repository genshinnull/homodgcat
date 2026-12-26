from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from typing import Literal

import tantivy
from tantivy import Occur, Order, Query, Schema

from homodgcat.core import tokenize as tok
from homodgcat.core.tokenize import parse_fuzzy_query, tokenize_stem_input
from homodgcat.core.types import Channel, Locale, SearchSort
from homodgcat.query._sql import ResolvedTextFilter
from homodgcat.query.models import ExactExpr, ExactOr, ExactQuery, ExactTerm, FuzzyQuery, TextQuery

_SEG_RE = re.compile(r"[^\W_]+")
_POSS_RE = re.compile(r"(?<=[^\W_])['\u2019]s(?=$|[\W_])", re.IGNORECASE)
_RUBY_SCALE, _EXACT_BM25, _STRONG_BM25, _TIE_BM25 = 1.1, 0.5, 0.3, 0.05
CHS_HAMMING1_MIN_LEN, CHS_HAMMING1_MAX_LEN = 4, 8
SORT_SPECS: dict[SearchSort, tuple[str | None, Order | None]] = {
    "relevance": (None, None),
    "newest": ("browse_newest_key", Order.Desc),
    "oldest": ("browse_oldest_key", Order.Asc),
    "alpha_asc": ("alpha_rank", Order.Asc),
    "alpha_desc": ("alpha_rank", Order.Desc),
    "length_asc": ("length_sort_key", Order.Asc),
    "length_desc": ("length_sort_key", Order.Desc),
}
_PAIR_FS = {
    (False, False): "pair_first_seen_codes_latest_rel",
    (False, True): "pair_first_seen_codes_latest_beta",
    (True, False): "pair_first_seen_codes_rel",
    (True, True): "pair_first_seen_codes_all",
}
_CHS_LIT = {
    "sub": tok.literal_unigram_tokens,
    "prefix": tok.literal_unigram_starts_with_tokens,
    "exact": tok.literal_unigram_exact_tokens,
}

type _Mode = Literal["sub", "prefix", "exact"]
type _F2 = tuple[float, float]


def _zm(q: Query) -> tuple[Occur, Query]:
    return (Occur.Must, Query.const_score_query(q, 0.0))


def _comb(qs: Sequence[Query], occ: Occur = Occur.Should) -> Query:
    if not qs:
        return Query.empty_query()
    return qs[0] if len(qs) == 1 else Query.boolean_query([(occ, q) for q in qs])


def _pot(s: Schema, fld: str, ts: Sequence[str | tuple[int, str]], slop: int = 0) -> Query:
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


@functools.lru_cache(maxsize=1)
def _en_stem_analyzer() -> tantivy.TextAnalyzer:
    b = tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple())
    b = b.filter(tantivy.Filter.remove_long(40)).filter(tantivy.Filter.lowercase())
    return b.filter(tantivy.Filter.stemmer("english")).build()


def en_stem_word(word: str) -> str:
    return ts[0] if (ts := _en_stem_analyzer().analyze(word)) else ""


def _partial(
    out: list[Query],
    s: Schema,
    ts: Sequence[str],
    bfl: float,
    span: float,
    n: int,
    phr: bool = False,
) -> None:
    if not ts:
        return
    u = span / (n * len(ts))
    b = (0.35 * u) / (len(ts) * (200.0 if phr else 100.0))
    specs = (("ruby_lit_uni", bfl / n + 0.35 * u, _RUBY_SCALE), ("lit_uni", bfl / n, 1.0))
    for fld, fl, sc in specs:
        sub = [_pot(s, fld, list(t)) if phr else Query.term_query(s, fld, t) for t in ts]
        uq = _comb([Query.const_score_query(q, u) for q in sub])
        cs = [(Occur.Must, uq), (Occur.Should, Query.boost_query(_comb(sub), b * sc))]
        if fl > 0.0:
            cs.append((Occur.Should, Query.const_score_query(uq, fl)))
        out.append(Query.boolean_query(cs))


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
    ts = (tok.literal_starts_with_tokens if mode == "prefix" else tok.literal_exact_tokens)(
        txt, case_sensitive=cs
    )
    return (_pot(s, f"{pfx}lit_bi{sfx}", ts), len(ts)) if ts else None


def _lit_bs(
    s: Schema,
    txt: str,
    sc: float,
    loc: Locale,
    mode: _Mode = "sub",
    cs: bool = False,
    fls: _F2 = (1_050.0, 1_000.0),
    const: bool = False,
) -> list[Query]:
    out: list[Query] = []
    for pfx, fl, w in (("ruby_", fls[0], _RUBY_SCALE), ("", fls[1], 1.0)):
        if (r := _lit_q(s, pfx, txt, loc, mode, cs)) is None:
            continue
        if const:
            out.append(Query.const_score_query(r[0], sc * fl))
        else:
            out.append(_floored(r[0], sc * fl, (sc * _EXACT_BM25 * w) / r[1]))
    return out


def _unquoted_bs(s: Schema, term: str, n: int, loc: Locale) -> list[Query]:
    sc = 1.0 / n
    out = _lit_bs(s, term, sc, loc)
    if "\u2019" in term:
        out.extend(_lit_bs(s, term.replace("\u2019", "'"), sc, loc))
    segs = _SEG_RE.findall(term)
    if len(segs) == 1 and segs[0] != term:
        out.extend(_lit_bs(s, segs[0], sc, loc, fls=(840.0, 800.0)))
    elif loc == "EN" and len(segs) >= 2 and all(len(x) >= 2 for x in segs):
        out.extend(_lit_bs(s, "".join(segs), sc, loc, fls=(840.0, 800.0)))
    return out


def _max_leaves(e: ExactExpr) -> int:
    if isinstance(e, ExactTerm):
        return 1
    cs = (_max_leaves(c) for c in e.clauses)
    return max(cs) if isinstance(e, ExactOr) else sum(cs)


def _compile_exact(s: Schema, expr: ExactExpr, loc: Locale, cs: bool = False) -> Query:
    def _go(node: ExactExpr, b: float | None) -> Query:
        if isinstance(node, ExactTerm):
            if b is None:
                qs = [r[0] for p in ("", "ruby_") if (r := _lit_q(s, p, node.text, loc, "sub", cs))]
                return _comb(qs)
            bs = [
                *_lit_bs(s, node.text, b, loc, "exact", cs, (10_500.0, 10_000.0), True),
                *_lit_bs(s, node.text, b, loc, "prefix", cs, (6_300.0, 6_000.0)),
                *_lit_bs(s, node.text, b, loc, "sub", cs),
            ]
            return _dmax(bs) or Query.empty_query()
        if isinstance(node, ExactOr):
            obs = [_go(c, b) for c in node.clauses]
            return _comb(obs) if b is None else (_dmax(obs) or Query.empty_query())
        if b is None:
            cls = [(Occur.Must, _go(c, None)) for c in node.clauses]
        else:
            ws = [_max_leaves(c) for c in node.clauses]
            if (tot := sum(ws)) <= 0:
                return Query.empty_query()
            cls = [(Occur.Must, _go(c, b * w / tot)) for c, w in zip(node.clauses, ws, strict=True)]
        for e in node.exclude:
            cls.append((Occur.MustNot, Query.const_score_query(_go(e, None), 0.0)))
        if not cls:
            return Query.empty_query()
        return cls[0][1] if len(cls) == 1 and cls[0][0] == Occur.Must else Query.boolean_query(cls)

    return _go(expr, 1.0)


def _chs_ham1(s: Schema, fld: str, uni: Sequence[str]) -> Query | None:
    qs: list[Query] = []
    for d in range(len(uni)):
        kept: list[str | tuple[int, str]] = [
            (i - (d == 0), ch) for i, ch in enumerate(uni) if i != d
        ]
        if len({ch for i, ch in enumerate(uni) if i != d}) >= 2:
            qs.append(Query.phrase_query(s, fld, kept, slop=0))
    return _dmax(qs)


def _chs_fuzzy(s: Schema, term: str, n: int) -> Query | None:
    bs = _unquoted_bs(s, term, n, "CHS")
    if not tok.has_cjk(term):
        return _dmax(bs)
    uni, bi = tok.tokenize_unigram(term), tok.tokenize_bigram(term)
    if len(uni) >= 2:
        if len(set(uni)) >= 2:
            bq, rq = _pot(s, "lit_uni", uni, 2), _pot(s, "ruby_lit_uni", uni, 2)
            _tier(bs, bq, rq, 380.0 / n, 350.0 / n, _STRONG_BM25 / (n * len(uni)))
            if CHS_HAMMING1_MIN_LEN <= len(uni) <= CHS_HAMMING1_MAX_LEN:
                bh, rh = _chs_ham1(s, "lit_uni", uni), _chs_ham1(s, "ruby_lit_uni", uni)
                if bh is not None and rh is not None:
                    _tier(bs, bh, rh, 230.0 / n, 200.0 / n, _STRONG_BM25 / (n * (len(uni) - 1)))
        if ubi := list(dict.fromkeys(bi)):
            _partial(bs, s, ubi, 50.0, 100.0, n, True)
    if 2 <= len(uni) <= 6 and (na := [c for c in dict.fromkeys(uni) if not c.isascii()]):
        _partial(bs, s, na, 0.0, 30.0, n)
    return _dmax(bs)


def _en_fuzzy(idx: tantivy.Index, s: Schema, term: str, n: int) -> Query | None:
    bs = _unquoted_bs(s, term, n, "EN")
    stripped = _POSS_RE.sub("", term)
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
        specs = (
            ("ruby_stem", "ruby_lit_bi", 380.0 / n, _RUBY_SCALE),
            ("value_stem", "lit_bi", 350.0 / n, 1.0),
        )
        for sf, bf, fl, sc in specs:
            fq = Query.const_score_query(Query.all_query(), fl)
            cs = [(Occur.Must, Query.boost_query(_sq(sf, True), wb * sc)), (Occur.Should, fq)]
            if ubi:
                tq = _comb([Query.term_query(s, bf, b) for b in ubi])
                cs.append((Occur.Should, Query.boost_query(tq, (_TIE_BM25 * sc) / (n * len(ubi)))))
            bs.append(Query.boolean_query(cs))
    return _dmax(bs)


def _exp_apos(xs: Sequence[str]) -> list[str]:
    return list(
        dict.fromkeys(
            v for c in xs for v in ((c, c.replace("\u2019", "'")) if "\u2019" in c else (c,))
        )
    )


def _build_fuzzy(idx: tantivy.Index, q: FuzzyQuery, loc: Locale) -> Query:
    s, raw = idx.schema, parse_fuzzy_query(q.text)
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
    if len(parts) < len(raw) and '"' not in rs:
        hc, sc = [rs], list(dict.fromkeys([*pc, rs]))
    else:
        hc = sc = pc
    hc_e, sc_e, bs = _exp_apos(hc), _exp_apos(sc), list[Query]()
    for cands, mode, fls in (
        (hc_e, "exact", (10_500.0, 10_000.0)),
        (sc_e, "prefix", (6_300.0, 6_000.0)),
        (sc_e if n >= 2 else (), "sub", (2_650.0, 2_500.0)),
    ):
        for c in cands:
            bs.extend(_lit_bs(s, c, 1.0, loc, mode, False, fls, True))
    bon = _dmax(bs)
    return core if bon is None else Query.boolean_query([(Occur.Must, core), (Occur.Should, bon)])


def _tset(s: Schema, fld: str, vs: Sequence[str]) -> tuple[Occur, Query]:
    return _zm(_comb([Query.term_query(s, fld, v) for v in vs]))


def _src_f(s: Schema, srcs: Sequence[str]) -> tuple[Occur, Query] | None:
    return _tset(s, "text_source", u) if 1 <= len(u := list(dict.fromkeys(srcs))) < 3 else None


def _text_q(idx: tantivy.Index, q: TextQuery | None, loc: Locale) -> Query:
    if q is None:
        return Query.all_query()
    if isinstance(q, ExactQuery):
        if q.case_sensitive and loc == "CHS":
            raise ValueError("case_sensitive=True is only supported for locale='EN'")
        return _compile_exact(idx.schema, q.expr, loc, q.case_sensitive)
    return _build_fuzzy(idx, q, loc)


def build_search_query(
    index: tantivy.Index,
    query: TextQuery | None,
    rf: ResolvedTextFilter,
    *,
    locale: Locale,
    changelog_scope_token: str | None = None,
) -> Query:
    s, bq, is_b = index.schema, _text_q(index, query, locale), rf.channel == "BETA"
    ch = "beta" if is_b else "rel"
    scope = f"latest_{ch}" if not rf.include_history else (None if is_b else "has_rel")
    cls: list[tuple[Occur, Query]] = []
    for fld, val in (("scopes", scope), ("changelog_scopes", changelog_scope_token)):
        if val is not None:
            cls.append(_zm(Query.term_query(s, fld, val)))
    scoped = (
        ("excel", rf.excel_filename),
        ("talk_role", rf.talk_role_id),
        ("collection", rf.collection_id),
        ("chapter", rf.chapter_id),
        ("activity", rf.activity_id),
    )
    for k, v in scoped:
        if v is not None:
            cls.append(_zm(Query.term_query(s, f"{k}_scopes", f"{ch}:{v}")))
    if rf.speaker_ids is not None:
        cls.append(_tset(s, "speaker_scopes", [f"{ch}:{i}" for i in rf.speaker_ids]))
    if (sc := _src_f(s, rf.text_sources)) is not None:
        cls.append(sc)
    mn, mx = rf.first_seen_min_code, rf.first_seen_max_code
    if mn is not None or mx is not None:
        inv = rf.first_seen_kind != "value"
        fld = _PAIR_FS[(rf.include_history, is_b)] if inv else "value_first_seen_code"
        ft = tantivy.FieldType.Unsigned
        rq = Query.range_query(
            s, fld, ft, mn, mx, include_lower=True, include_upper=True, use_inverted_index=inv
        )
        cls.append(_zm(rq))
    if rf.ref_kinds:
        cls.append(_tset(s, "ref_scopes", [f"{ch}:{rk}" for rk in rf.ref_kinds]))
    return Query.boolean_query([(Occur.Must, bq), *cls]) if cls else bq


def build_old_changelog_query(
    index: tantivy.Index, query: TextQuery | None, rf: ResolvedTextFilter, *, locale: Locale
) -> Query:
    s = index.schema
    cls = [
        (Occur.Must, _text_q(index, query, locale)),
        _zm(Query.term_query(s, "changelog_scopes", f"{rf.channel.lower()}:modified_old")),
    ]
    if (sc := _src_f(s, rf.text_sources)) is not None:
        cls.append(sc)
    return Query.boolean_query(cls)


def build_changelog_scope_query(schema: Schema, *, channel: Channel, scope: str) -> Query:
    return Query.term_query(schema, "changelog_scopes", f"{channel.lower()}:{scope}")
