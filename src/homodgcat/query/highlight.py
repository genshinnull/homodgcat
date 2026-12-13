from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from homodgcat.core import tokenize as tok
from homodgcat.core.ruby import RubyAnnotation
from homodgcat.core.types import Locale
from homodgcat.query import models as m
from homodgcat.query.tantivy_query import (
    CHS_HAMMING1_MAX_LEN,
    CHS_HAMMING1_MIN_LEN,
    en_stem_word,
)

_WORD_RE = re.compile(r"[^\W_]+")
_POSSESSIVE_S_RE = re.compile(r"(?<=[^\W_])['\u2019]s(?=$|[\W_])", re.IGNORECASE)


def _merge_spans(raw: list[tuple[int, int]]) -> list[m.HighlightSpan]:
    if not raw:
        return []
    raw.sort()
    merged = [raw[0]]
    for start, end in raw[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return [m.HighlightSpan(start=start, end=end) for start, end in merged]


def _find_all(haystack: str, needle: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if not needle:
        return out
    pos, step = 0, len(needle)
    while (idx := haystack.find(needle, pos)) != -1:
        out.append((idx, idx + step))
        pos = idx + step
    return out


def _find_all_overlapping(haystack: str, needle: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if not needle:
        return out
    pos, step = 0, len(needle)
    while (idx := haystack.find(needle, pos)) != -1:
        out.append((idx, idx + step))
        pos = idx + 1
    return out


def _literal_spans(text: str, terms: Sequence[str], case_sensitive: bool) -> list[tuple[int, int]]:
    if not text or not terms:
        return []
    haystack = text if case_sensitive else text.lower()
    needles = [term if case_sensitive else term.lower() for term in terms if term]
    if case_sensitive or len(haystack) == len(text):
        return [span for needle in needles if needle for span in _find_all(haystack, needle)]
    orig_ranges = [(idx, idx + 1) for idx, char in enumerate(text) for _ in char.lower()]
    return [
        span
        for needle in needles
        if needle
        for start, end in _find_all(haystack, needle)
        for span in orig_ranges[start:end]
    ]


def _matched_exact_terms(
    expr: m.ExactExpr,
    text: str,
    rubies: Sequence[RubyAnnotation],
    case_sensitive: bool,
) -> list[str]:
    haystacks = [
        segment if case_sensitive else segment.lower()
        for segment in (text, *(ruby.text for ruby in rubies))
        if segment
    ]
    if not haystacks:
        return []
    cache: dict[str, bool] = {}

    def _eval(node: m.ExactExpr) -> tuple[bool, list[str]]:
        if isinstance(node, m.ExactTerm):
            if node.text not in cache:
                needle = node.text if case_sensitive else node.text.lower()
                cache[node.text] = bool(needle) and any(needle in hay for hay in haystacks)
            return (True, [node.text]) if cache[node.text] else (False, [])
        if isinstance(node, m.ExactOr):
            hits = [terms for clause in node.clauses for ok, terms in [_eval(clause)] if ok]
            return bool(hits), [term for group in hits for term in group]
        matched_terms: list[str] = []
        for clause in node.clauses:
            ok, terms = _eval(clause)
            if not ok:
                return False, []
            matched_terms.extend(terms)
        return (
            (True, matched_terms)
            if node.clauses and not any(_eval(excl)[0] for excl in node.exclude)
            else (False, [])
        )

    matched, terms = _eval(expr)
    return list(dict.fromkeys(terms)) if matched else []


def _within_damerau_1(source: str, target: str) -> bool:
    len_s, len_t = len(source), len(target)
    if abs(len_s - len_t) > 1:
        return False
    idx, limit = 0, min(len_s, len_t)
    while idx < limit and source[idx] == target[idx]:
        idx += 1
    if idx == limit:
        return True
    if len_s == len_t:
        if source[idx + 1 :] == target[idx + 1 :]:
            return True
        return (
            idx + 1 < len_s
            and source[idx] == target[idx + 1]
            and source[idx + 1] == target[idx]
            and source[idx + 2 :] == target[idx + 2 :]
        )
    if len_s < len_t:
        return source[idx:] == target[idx + 1 :]
    return source[idx + 1 :] == target[idx:]


def _fuzzy_stem_matches(q_stem: str, d_stem: str) -> bool:
    if d_stem == q_stem:
        return True
    q_len = len(q_stem)
    if q_len < 4:
        return False
    if d_stem.startswith(q_stem):
        return True
    return any(
        _within_damerau_1(q_stem, d_stem[:prefix_len])
        for prefix_len in (q_len - 1, q_len, q_len + 1)
        if prefix_len <= len(d_stem)
    )


def _chs_slop2_hits(clean_text: str, unigrams: Sequence[str]) -> list[tuple[int, int]]:
    target_len, text_len = len(unigrams), len(clean_text)
    if target_len < 2 or text_len < target_len:
        return []
    hits: list[tuple[int, int]] = []
    first = unigrams[0]
    for idx, ch in enumerate(clean_text):
        if ch != first:
            continue
        matched = [idx]
        pos, gaps = idx, 0
        for target_ch in unigrams[1:]:
            found = -1
            for step in range(1, 4 - gaps):
                nxt = pos + step
                if nxt < text_len and clean_text[nxt] == target_ch:
                    found = nxt
                    break
            if found == -1:
                break
            gaps += found - pos - 1
            pos = found
            matched.append(pos)
        else:
            hits.extend((char_idx, char_idx + 1) for char_idx in matched)
    return hits


def _chs_hamming1_hits(clean_text: str, unigrams: Sequence[str]) -> list[tuple[int, int]]:
    target_len, text_len = len(unigrams), len(clean_text)
    if not (CHS_HAMMING1_MIN_LEN <= target_len <= CHS_HAMMING1_MAX_LEN):
        return []
    hits: list[tuple[int, int]] = []
    for drop in range(target_len):
        prefix = "".join(unigrams[:drop])
        suffix = "".join(unigrams[drop + 1 :])
        if len(set(prefix + suffix)) < 2:
            continue
        if drop == 0:
            hits.extend(_find_all_overlapping(clean_text, suffix))
        elif drop == target_len - 1:
            hits.extend(_find_all_overlapping(clean_text, prefix))
        elif text_len >= target_len:
            for start, end in _find_all_overlapping(clean_text, prefix):
                suf_start = end + 1
                suf_end = suf_start + len(suffix)
                if suf_end <= text_len and clean_text[suf_start:suf_end] == suffix:
                    hits.append((start, end))
                    hits.append((suf_start, suf_end))
    return hits


def _fuzzy_term_hits(
    clean_text: str, term: str, locale: Locale
) -> tuple[int, list[tuple[int, int]]]:
    lit_hits = _find_all(clean_text, term)
    if "\u2019" in term:
        lit_hits.extend(_find_all(clean_text, term.replace("\u2019", "'")))
    segments = _WORD_RE.findall(term)
    if not lit_hits:
        if len(segments) == 1 and segments[0] != term:
            lit_hits = _find_all(clean_text, segments[0])
        elif locale == "EN" and len(segments) >= 2 and all(len(seg) >= 2 for seg in segments):
            lit_hits = _find_all(clean_text, "".join(segments))
    if lit_hits:
        return 3, lit_hits
    if locale == "EN":
        stripped = _POSSESSIVE_S_RE.sub("", term)
        q_stems = list(
            dict.fromkeys(
                stem for word in _WORD_RE.findall(stripped) if (stem := en_stem_word(word))
            )
        )
        if not q_stems:
            return 0, []
        en_hits = [
            (match.start(), match.end())
            for match in _WORD_RE.finditer(clean_text)
            if (d_stem := en_stem_word(match.group(0)))
            and any(_fuzzy_stem_matches(q_stem, d_stem) for q_stem in q_stems)
        ]
        return (2, en_hits) if en_hits else (0, [])
    if not tok.has_cjk(term):
        return 0, []
    unigrams = tok.tokenize_unigram(term)
    if len(unigrams) >= 2 and len(set(unigrams)) >= 2:
        if slop_hits := _chs_slop2_hits(clean_text, unigrams):
            return 2, slop_hits
        if hamming_hits := _chs_hamming1_hits(clean_text, unigrams):
            return 2, hamming_hits
    bigrams = list(dict.fromkeys(tok.tokenize_bigram(term)))
    if spans := [span for bigram in bigrams for span in _find_all(clean_text, bigram)]:
        return 1, spans
    if len(unigrams) > 6:
        return 0, []
    uni_spans = [
        span
        for char in dict.fromkeys(unigrams)
        if len(unigrams) == 1 or not char.isascii()
        for span in _find_all(clean_text, char)
    ]
    return (0, uni_spans) if uni_spans else (0, [])


def _lower_with_ranges(text: str) -> tuple[str, list[tuple[int, int]]]:
    if not text:
        return "", []
    lowered = text.lower()
    if len(lowered) == len(text):
        return lowered, [(idx, idx + 1) for idx in range(len(text))]
    return lowered, [(idx, idx + 1) for idx, char in enumerate(text) for _ in char.lower()]


def _normalize_with_ranges(text: str) -> tuple[str, list[tuple[int, int]]]:
    if not text:
        return "", []
    clean_chars: list[str] = []
    orig_ranges: list[tuple[int, int]] = []
    idx, text_len = 0, len(text)
    while idx < text_len:
        end = idx + 1
        while end < text_len and (
            unicodedata.combining(text[end]) != 0 or unicodedata.category(text[end]) in ("Mn", "Mc")
        ):
            end += 1
        for char in unicodedata.normalize("NFKC", text[idx:end]).lower():
            clean_chars.append(char)
            orig_ranges.append((idx, end))
        idx = end
    return "".join(clean_chars), orig_ranges


def _fuzzy_segments_spans(
    segments: Sequence[str], quoted: Sequence[str], unquoted: Sequence[str], locale: Locale
) -> list[list[m.HighlightSpan]]:
    raw_per_seg: list[list[tuple[int, int]]] = [
        _literal_spans(segment, quoted, False) if quoted and segment else [] for segment in segments
    ]
    if unquoted:
        prepare = _lower_with_ranges if locale == "CHS" else _normalize_with_ranges
        normalized = [prepare(segment) for segment in segments]
        for raw_term in unquoted:
            term = raw_term.lower() if locale == "CHS" else tok.normalize_for_search(raw_term)
            if not term:
                continue
            per_seg = [
                _fuzzy_term_hits(clean_text, term, locale) if clean_text else (0, [])
                for clean_text, _ in normalized
            ]
            best_tier = max((tier for tier, spans in per_seg if spans), default=0)
            for seg_idx, (tier, spans) in enumerate(per_seg):
                if not spans or (best_tier >= 1 and tier == 0):
                    continue
                orig_ranges = normalized[seg_idx][1]
                for start, end in spans:
                    raw_per_seg[seg_idx].extend(orig_ranges[start:end])
    return [_merge_spans(raw) for raw in raw_per_seg]


def compute_highlights(
    text: str, rubies: Sequence[RubyAnnotation], query: m.TextQuery | None, *, locale: Locale
) -> tuple[list[m.HighlightSpan], list[m.RubyHighlight]]:
    if query is None:
        return [], []
    if isinstance(query, m.ExactQuery):
        terms = _matched_exact_terms(query.expr, text, rubies, query.case_sensitive)
        if not terms:
            return [], []

        def _highlight_text(segment: str) -> list[m.HighlightSpan]:
            return _merge_spans(_literal_spans(segment, terms, query.case_sensitive))

        return _highlight_text(text), [
            m.RubyHighlight(ruby_index=idx, spans=spans)
            for idx, ruby in enumerate(rubies)
            if (spans := _highlight_text(ruby.text))
        ]
    parts = [
        part
        for part in tok.parse_fuzzy_query(query.text)
        if part.quoted or tok.tokenize_unigram(part.text)
    ]
    if not parts:
        return [], []
    quoted_terms = list(dict.fromkeys(part.text for part in parts if part.quoted))
    unquoted_terms = list(dict.fromkeys(part.text for part in parts if not part.quoted))
    all_spans = _fuzzy_segments_spans(
        [text, *(ruby.text for ruby in rubies)], quoted_terms, unquoted_terms, locale
    )
    return all_spans[0], [
        m.RubyHighlight(ruby_index=idx, spans=spans)
        for idx, spans in enumerate(all_spans[1:])
        if spans
    ]
