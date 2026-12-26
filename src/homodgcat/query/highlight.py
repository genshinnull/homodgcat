from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from homodgcat.core import tokenize as tok
from homodgcat.core.ruby import RubyAnnotation
from homodgcat.core.types import Locale
from homodgcat.query import models as m
from homodgcat.query.tantivy_query import CHS_HAMMING1_MAX_LEN, CHS_HAMMING1_MIN_LEN, en_stem_word

_WORD_RE = re.compile(r"[^\W_]+")
_POSS_RE = re.compile(r"(?<=[^\W_])['\u2019]s(?=$|[\W_])", re.IGNORECASE)

type _Span = tuple[int, int]


def _merge(raw: list[_Span]) -> list[m.HighlightSpan]:
    if not raw:
        return []
    raw.sort()
    out = [raw[0]]
    for s, e in raw[1:]:
        if s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return [m.HighlightSpan(start=s, end=e) for s, e in out]


def _find_all(hay: str, needle: str, overlap: bool = False) -> list[_Span]:
    out, pos, step = list[_Span](), 0, len(needle)
    while step and (idx := hay.find(needle, pos)) != -1:
        out.append((idx, idx + step))
        pos = idx + (1 if overlap else step)
    return out


def _prep(text: str, nfkc: bool) -> tuple[str, list[_Span]]:
    if not text:
        return "", []
    if not nfkc:
        lo = text.lower()
        return lo, (
            [(i, i + 1) for i in range(len(text))]
            if len(lo) == len(text)
            else [(i, i + 1) for i, ch in enumerate(text) for _ in ch.lower()]
        )
    cs, rs, i, n = list[str](), list[_Span](), 0, len(text)
    while i < n:
        end = i + 1
        while end < n and (
            unicodedata.combining(text[end]) or unicodedata.category(text[end]) in ("Mn", "Mc")
        ):
            end += 1
        for ch in unicodedata.normalize("NFKC", text[i:end]).lower():
            cs.append(ch)
            rs.append((i, end))
        i = end
    return "".join(cs), rs


def _lit_spans(text: str, terms: Sequence[str], cs: bool) -> list[_Span]:
    if not text or not terms:
        return []
    hay = text if cs else text.lower()
    spans = [s for t in terms if t and (n := t if cs else t.lower()) for s in _find_all(hay, n)]
    if cs or len(hay) == len(text):
        return spans
    orig = [(i, i + 1) for i, ch in enumerate(text) for _ in ch.lower()]
    return [r for s, e in spans for r in orig[s:e]]


def _matched_exact(expr: m.ExactExpr, segs: Sequence[str], cs: bool) -> list[str]:
    if not (hays := [s if cs else s.lower() for s in segs if s]):
        return []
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
        if not res or not all(ok for ok, _ in res) or any(_ev(ex)[0] for ex in node.exclude):
            return False, []
        return True, [t for _, ts in res for t in ts]

    ok, ts = _ev(expr)
    return list(dict.fromkeys(ts)) if ok else []


def _damerau_1(s: str, t: str) -> bool:
    ls, lt = len(s), len(t)
    if abs(ls - lt) > 1:
        return False
    lim = min(ls, lt)
    if (i := next((k for k in range(lim) if s[k] != t[k]), lim)) == lim:
        return True
    if ls == lt:
        return s[i + 1 :] == t[i + 1 :] or (
            i + 1 < ls and s[i] == t[i + 1] and s[i + 1] == t[i] and s[i + 2 :] == t[i + 2 :]
        )
    return s[i:] == t[i + 1 :] if ls < lt else s[i + 1 :] == t[i:]


def _stem_ok(q: str, d: str) -> bool:
    if d == q or ((ql := len(q)) >= 4 and d.startswith(q)):
        return True
    return ql >= 4 and any(_damerau_1(q, d[:n]) for n in (ql - 1, ql, ql + 1) if n <= len(d))


def _chs_slop2(clean: str, uni: Sequence[str]) -> list[_Span]:
    ml, nl, hits = len(uni), len(clean), list[_Span]()
    for i, ch in enumerate(clean if 2 <= ml <= nl else ""):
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
            hits.extend((k, k + 1) for k in ms)
    return hits


def _chs_ham1(clean: str, uni: Sequence[str]) -> list[_Span]:
    n, nl, hits = len(uni), len(clean), list[_Span]()
    for d in range(n) if CHS_HAMMING1_MIN_LEN <= n <= CHS_HAMMING1_MAX_LEN else ():
        pfx, sfx = "".join(uni[:d]), "".join(uni[d + 1 :])
        if len(set(pfx + sfx)) < 2:
            continue
        if not pfx or not sfx:
            hits.extend(_find_all(clean, pfx or sfx, True))
        elif nl >= n:
            for s, e in _find_all(clean, pfx, True):
                if (se := e + 1 + len(sfx)) <= nl and clean[e + 1 : se] == sfx:
                    hits.extend(((s, e), (e + 1, se)))
    return hits


def _fuzzy_hits(clean: str, term: str, loc: Locale) -> tuple[int, list[_Span]]:
    lit = _find_all(clean, term)
    if "\u2019" in term:
        lit.extend(_find_all(clean, term.replace("\u2019", "'")))
    if not lit:
        segs = _WORD_RE.findall(term)
        if len(segs) == 1 and segs[0] != term:
            lit = _find_all(clean, segs[0])
        elif loc == "EN" and len(segs) >= 2 and all(len(s) >= 2 for s in segs):
            lit = _find_all(clean, "".join(segs))
    if lit:
        return 3, lit
    if loc == "EN":
        ws = _WORD_RE.findall(_POSS_RE.sub("", term))
        qs = list(dict.fromkeys(s for w in ws if (s := en_stem_word(w))))
        en = [
            (mo.start(), mo.end())
            for mo in _WORD_RE.finditer(clean)
            if qs and (d := en_stem_word(mo.group(0))) and any(_stem_ok(q, d) for q in qs)
        ]
        return (2, en) if en else (0, [])
    if not tok.has_cjk(term):
        return 0, []
    uni = tok.tokenize_unigram(term)
    if (
        len(uni) >= 2
        and len(set(uni)) >= 2
        and (hs := _chs_slop2(clean, uni) or _chs_ham1(clean, uni))
    ):
        return 2, hs
    if bs := [s for b in dict.fromkeys(tok.tokenize_bigram(term)) for s in _find_all(clean, b)]:
        return 1, bs
    u_cs = [c for c in dict.fromkeys(uni) if len(uni) == 1 or not c.isascii()]
    return (0, [s for c in u_cs for s in _find_all(clean, c)]) if len(uni) <= 6 else (0, [])


def compute_highlights(
    text: str, rubies: Sequence[RubyAnnotation], query: m.TextQuery | None, *, locale: Locale
) -> tuple[list[m.HighlightSpan], list[m.RubyHighlight]]:
    if query is None:
        return [], []
    segs = [text, *(r.text for r in rubies)]
    if isinstance(query, m.ExactQuery):
        if not (ts := _matched_exact(query.expr, segs, query.case_sensitive)):
            return [], []
        raw = [_lit_spans(s, ts, query.case_sensitive) for s in segs]
    else:
        raw_p = tok.parse_fuzzy_query(query.text)
        if not (parts := [p for p in raw_p if p.quoted or tok.tokenize_unigram(p.text)]):
            return [], []
        qt = list(dict.fromkeys(p.text for p in parts if p.quoted))
        ut = list(dict.fromkeys(p.text for p in parts if not p.quoted))
        raw = [_lit_spans(seg, qt, False) if qt and seg else [] for seg in segs]
        if ut:
            norm = [_prep(seg, locale != "CHS") for seg in segs]
            for rt in ut:
                if not (t := rt.lower() if locale == "CHS" else tok.normalize_for_search(rt)):
                    continue
                per = [_fuzzy_hits(c, t, locale) if c else (0, []) for c, _ in norm]
                best = max((tr for tr, sp in per if sp), default=0)
                for idx, (tr, sp) in enumerate(per):
                    if sp and not (best >= 1 and tr == 0):
                        raw[idx].extend(r for s, e in sp for r in norm[idx][1][s:e])
    spans = [_merge(r) for r in raw]
    return spans[0], [m.RubyHighlight(ruby_index=i, spans=s) for i, s in enumerate(spans[1:]) if s]
