from __future__ import annotations

import functools
import re
from collections.abc import Sequence

import tantivy
from tantivy import (
    FieldType,
    Filter,
    Occur,
    Order,
    Query,
    Schema,
    TextAnalyzer,
    TextAnalyzerBuilder,
    Tokenizer,
)

from homodgcat.core import tokenize as tok
from homodgcat.core.tokenize import parse_fuzzy_query, tokenize_stem_input
from homodgcat.core.types import Channel, Locale, SearchSort
from homodgcat.query._validation import _ResolvedTextFilter
from homodgcat.query.models import ExactExpr, ExactOr, ExactQuery, ExactTerm, FuzzyQuery, TextQuery

_SEGMENT_RE = re.compile(r"[^\W_]+")
_POSSESSIVE_S_RE = re.compile(r"(?<=[^\W_])['\u2019]s(?=$|[\W_])", re.IGNORECASE)
_RUBY_SCALE = 1.1
_EXACT_BM25 = 0.5
_STRONG_BM25 = 0.3
_FUZZY_TIEBREAK_BM25 = 0.05
CHS_HAMMING1_MIN_LEN = 4
CHS_HAMMING1_MAX_LEN = 8
SORT_SPECS: dict[SearchSort, tuple[str | None, Order | None]] = {
    "relevance": (None, None),
    "newest": ("browse_newest_key", Order.Desc),
    "oldest": ("browse_oldest_key", Order.Asc),
    "alpha_asc": ("alpha_rank", Order.Asc),
    "alpha_desc": ("alpha_rank", Order.Desc),
    "length_asc": ("length_sort_key", Order.Asc),
    "length_desc": ("length_sort_key", Order.Desc),
}
_PAIR_FIRST_SEEN_FIELDS = {
    (False, False): "pair_first_seen_codes_latest_rel",
    (False, True): "pair_first_seen_codes_latest_beta",
    (True, False): "pair_first_seen_codes_rel",
    (True, True): "pair_first_seen_codes_all",
}


def _zero_score_must(query: Query) -> tuple[Occur, Query]:
    return (Occur.Must, Query.const_score_query(query, 0.0))


def _combine_queries(queries: Sequence[Query], occur: Occur = Occur.Should) -> Query:
    if not queries:
        return Query.empty_query()
    return (
        queries[0]
        if len(queries) == 1
        else Query.boolean_query([(occur, sub_query) for sub_query in queries])
    )


def _phrase_or_term(
    schema: Schema, field_name: str, tokens: Sequence[str | tuple[int, str]], slop: int = 0
) -> Query:
    if not tokens:
        return Query.empty_query()
    if len(tokens) == 1:
        only = tokens[0]
        return Query.term_query(schema, field_name, only[1] if isinstance(only, tuple) else only)
    words: list[str | tuple[int, str]] = list(tokens)
    return Query.phrase_query(schema, field_name, words, slop=slop)


def _disjunction_max(branches: list[Query]) -> Query | None:
    if not branches:
        return None
    return branches[0] if len(branches) == 1 else Query.disjunction_max_query(branches, 0.0)


def _floored_query(query: Query, floor: float, boost: float = 1.0) -> Query:
    scored = query if boost == 1.0 else Query.boost_query(query, boost)
    if floor <= 0.0:
        return scored
    return Query.boolean_query(
        [(Occur.Must, scored), (Occur.Should, Query.const_score_query(Query.all_query(), floor))]
    )


def _append_tier_pair(
    branches: list[Query],
    base_query: Query,
    ruby_query: Query,
    *,
    ruby_floor: float,
    base_floor: float,
    bm25_boost: float,
) -> None:
    branches.append(_floored_query(ruby_query, ruby_floor, bm25_boost * _RUBY_SCALE))
    branches.append(_floored_query(base_query, base_floor, bm25_boost))


@functools.lru_cache(maxsize=1)
def _en_stem_analyzer() -> TextAnalyzer:
    return (
        TextAnalyzerBuilder(Tokenizer.simple())
        .filter(Filter.remove_long(40))
        .filter(Filter.lowercase())
        .filter(Filter.stemmer("english"))
        .build()
    )


def en_stem_word(word: str) -> str:
    tokens = _en_stem_analyzer().analyze(word)
    return tokens[0] if tokens else ""


def _append_partial_tier(
    branches: list[Query],
    schema: Schema,
    base_field: str,
    ruby_field: str,
    tokens: Sequence[str],
    *,
    base_floor: float,
    span: float,
    term_count: int,
    as_phrases: bool = False,
) -> None:
    if not tokens:
        return
    unit = span / (term_count * len(tokens))
    bm25_boost = (0.35 * unit) / (len(tokens) * (200.0 if as_phrases else 100.0))
    for field_name, floor, scale in (
        (ruby_field, base_floor / term_count + 0.35 * unit, _RUBY_SCALE),
        (base_field, base_floor / term_count, 1.0),
    ):
        sub_queries = [
            _phrase_or_term(schema, field_name, list(token))
            if as_phrases
            else Query.term_query(schema, field_name, token)
            for token in tokens
        ]
        unit_query = _combine_queries([Query.const_score_query(q, unit) for q in sub_queries])
        bm25_query = _combine_queries(sub_queries)
        clauses: list[tuple[Occur, Query]] = [
            (Occur.Must, unit_query),
            (Occur.Should, Query.boost_query(bm25_query, bm25_boost * scale)),
        ]
        if floor > 0.0:
            clauses.append((Occur.Should, Query.const_score_query(unit_query, floor)))
        branches.append(Query.boolean_query(clauses))


def _literal_substring_query(
    schema: Schema,
    field_prefix: str,
    text: str,
    *,
    locale: Locale,
    case_sensitive: bool = False,
) -> tuple[Query, int] | None:
    if locale == "CHS":
        unigrams = tok.literal_unigram_tokens(text)
        return (
            (_phrase_or_term(schema, f"{field_prefix}lit_uni", unigrams), len(unigrams))
            if unigrams
            else None
        )
    suffix = "_cs" if case_sensitive else ""
    if bigrams := tok.literal_bigram_tokens(text, case_sensitive=case_sensitive):
        return _phrase_or_term(schema, f"{field_prefix}lit_bi{suffix}", bigrams), len(bigrams)
    unigrams = tok.literal_unigram_tokens(text, case_sensitive=case_sensitive)
    return (
        (Query.term_query(schema, f"{field_prefix}lit_uni{suffix}", unigrams[0]), 1)
        if len(unigrams) == 1
        else None
    )


def _literal_starts_with_query(
    schema: Schema,
    field_prefix: str,
    text: str,
    *,
    locale: Locale,
    case_sensitive: bool = False,
) -> tuple[Query, int] | None:
    if locale == "CHS":
        tokens = tok.literal_unigram_starts_with_tokens(text)
        return (
            (_phrase_or_term(schema, f"{field_prefix}lit_uni", tokens), len(tokens))
            if tokens
            else None
        )
    suffix = "_cs" if case_sensitive else ""
    tokens = tok.literal_starts_with_tokens(text, case_sensitive=case_sensitive)
    return (
        (_phrase_or_term(schema, f"{field_prefix}lit_bi{suffix}", tokens), len(tokens))
        if tokens
        else None
    )


def _literal_exact_match_query(
    schema: Schema,
    field_prefix: str,
    text: str,
    *,
    locale: Locale,
    case_sensitive: bool = False,
) -> Query | None:
    if locale == "CHS":
        tokens = tok.literal_unigram_exact_tokens(text)
        return _phrase_or_term(schema, f"{field_prefix}lit_uni", tokens) if tokens else None
    suffix = "_cs" if case_sensitive else ""
    tokens = tok.literal_exact_tokens(text, case_sensitive=case_sensitive)
    return _phrase_or_term(schema, f"{field_prefix}lit_bi{suffix}", tokens) if tokens else None


def _add_exact_match_branches(
    branches: list[Query],
    schema: Schema,
    text: str,
    scale: float,
    *,
    locale: Locale,
    case_sensitive: bool = False,
) -> None:
    for field_prefix, score in (("ruby_", 10_500.0), ("", 10_000.0)):
        if (
            exact_query := _literal_exact_match_query(
                schema, field_prefix, text, locale=locale, case_sensitive=case_sensitive
            )
        ) is not None:
            branches.append(Query.const_score_query(exact_query, scale * score))


def _literal_exact_branches(
    schema: Schema,
    term: str,
    scale: float,
    *,
    locale: Locale,
    case_sensitive: bool = False,
    ruby_floor: float = 1_050.0,
    base_floor: float = 1_000.0,
) -> list[Query]:
    branches: list[Query] = []
    for field_prefix, floor, weight in (("ruby_", ruby_floor, _RUBY_SCALE), ("", base_floor, 1.0)):
        if (
            result := _literal_substring_query(
                schema, field_prefix, term, locale=locale, case_sensitive=case_sensitive
            )
        ) is not None:
            branches.append(
                _floored_query(result[0], scale * floor, (scale * _EXACT_BM25 * weight) / result[1])
            )
    return branches


def _unquoted_exact_branches(
    schema: Schema, term: str, term_count: int, *, locale: Locale
) -> list[Query]:
    scale = 1.0 / term_count
    branches = _literal_exact_branches(schema, term, scale, locale=locale)
    if "\u2019" in term:
        branches.extend(
            _literal_exact_branches(schema, term.replace("\u2019", "'"), scale, locale=locale)
        )
    segments = _SEGMENT_RE.findall(term)
    if len(segments) == 1 and segments[0] != term:
        branches.extend(
            _literal_exact_branches(
                schema, segments[0], scale, locale=locale, ruby_floor=840.0, base_floor=800.0
            )
        )
    elif locale == "EN" and len(segments) >= 2 and all(len(seg) >= 2 for seg in segments):
        branches.extend(
            _literal_exact_branches(
                schema, "".join(segments), scale, locale=locale, ruby_floor=840.0, base_floor=800.0
            )
        )
    return branches


def _max_leaves(expr: ExactExpr) -> int:
    if isinstance(expr, ExactTerm):
        return 1
    leaf_counts = (_max_leaves(clause) for clause in expr.clauses)
    return max(leaf_counts) if isinstance(expr, ExactOr) else sum(leaf_counts)


def _compile_exact_expr(
    schema: Schema,
    expr: ExactExpr,
    budget: float | None,
    *,
    locale: Locale,
    case_sensitive: bool = False,
) -> Query:
    if isinstance(expr, ExactTerm):
        if budget is None:
            return _combine_queries(
                [
                    result[0]
                    for field_prefix in ("", "ruby_")
                    if (
                        result := _literal_substring_query(
                            schema,
                            field_prefix,
                            expr.text,
                            locale=locale,
                            case_sensitive=case_sensitive,
                        )
                    )
                    is not None
                ]
            )
        branches: list[Query] = []
        _add_exact_match_branches(
            branches, schema, expr.text, budget, locale=locale, case_sensitive=case_sensitive
        )
        for field_prefix, floor, weight in (("ruby_", 6_300.0, _RUBY_SCALE), ("", 6_000.0, 1.0)):
            if (
                starts_with := _literal_starts_with_query(
                    schema, field_prefix, expr.text, locale=locale, case_sensitive=case_sensitive
                )
            ) is not None:
                branches.append(
                    _floored_query(
                        starts_with[0],
                        budget * floor,
                        (budget * _EXACT_BM25 * weight) / starts_with[1],
                    )
                )
        branches.extend(
            _literal_exact_branches(
                schema, expr.text, budget, locale=locale, case_sensitive=case_sensitive
            )
        )
        return _disjunction_max(branches) or Query.empty_query()
    if isinstance(expr, ExactOr):
        or_branches = [
            _compile_exact_expr(
                schema, clause, budget, locale=locale, case_sensitive=case_sensitive
            )
            for clause in expr.clauses
        ]
        return (
            _combine_queries(or_branches)
            if budget is None
            else (_disjunction_max(or_branches) or Query.empty_query())
        )
    if budget is None:
        clauses = [
            (
                Occur.Must,
                _compile_exact_expr(
                    schema, clause, None, locale=locale, case_sensitive=case_sensitive
                ),
            )
            for clause in expr.clauses
        ]
    else:
        weights = [_max_leaves(clause) for clause in expr.clauses]
        total_weight = sum(weights)
        if total_weight <= 0:
            return Query.empty_query()
        clauses = [
            (
                Occur.Must,
                _compile_exact_expr(
                    schema,
                    clause,
                    budget * (weight / total_weight),
                    locale=locale,
                    case_sensitive=case_sensitive,
                ),
            )
            for clause, weight in zip(expr.clauses, weights, strict=True)
        ]
    clauses.extend(
        (
            Occur.MustNot,
            Query.const_score_query(
                _compile_exact_expr(
                    schema, excl, None, locale=locale, case_sensitive=case_sensitive
                ),
                0.0,
            ),
        )
        for excl in expr.exclude
    )
    if not clauses:
        return Query.empty_query()
    return (
        clauses[0][1]
        if len(clauses) == 1 and clauses[0][0] == Occur.Must
        else Query.boolean_query(clauses)
    )


def _chs_hamming1_query(schema: Schema, field_name: str, unigrams: Sequence[str]) -> Query | None:
    count = len(unigrams)
    queries: list[Query] = []
    for drop in range(count):
        sub = tuple(unigrams[idx] for idx in range(count) if idx != drop)
        if len(set(sub)) < 2:
            continue
        words: list[str | tuple[int, str]] = [
            (idx - 1 if drop == 0 else idx, ch) for idx, ch in enumerate(unigrams) if idx != drop
        ]
        queries.append(Query.phrase_query(schema, field_name, words, slop=0))
    return _disjunction_max(queries)


def _build_chs_fuzzy_term_query(schema: Schema, term: str, term_count: int) -> Query | None:
    branches = _unquoted_exact_branches(schema, term, term_count, locale="CHS")
    if not tok.has_cjk(term):
        return _disjunction_max(branches)
    unigrams, bigrams = tok.tokenize_unigram(term), tok.tokenize_bigram(term)
    if len(unigrams) >= 2:
        if len(set(unigrams)) >= 2:
            _append_tier_pair(
                branches,
                _phrase_or_term(schema, "lit_uni", unigrams, slop=2),
                _phrase_or_term(schema, "ruby_lit_uni", unigrams, slop=2),
                ruby_floor=380.0 / term_count,
                base_floor=350.0 / term_count,
                bm25_boost=_STRONG_BM25 / (term_count * len(unigrams)),
            )
            if (
                CHS_HAMMING1_MIN_LEN <= len(unigrams) <= CHS_HAMMING1_MAX_LEN
                and (base_h1 := _chs_hamming1_query(schema, "lit_uni", unigrams)) is not None
                and (ruby_h1 := _chs_hamming1_query(schema, "ruby_lit_uni", unigrams)) is not None
            ):
                _append_tier_pair(
                    branches,
                    base_h1,
                    ruby_h1,
                    ruby_floor=230.0 / term_count,
                    base_floor=200.0 / term_count,
                    bm25_boost=_STRONG_BM25 / (term_count * (len(unigrams) - 1)),
                )
        if unique_bigrams := list(dict.fromkeys(bigrams)):
            _append_partial_tier(
                branches,
                schema,
                "lit_uni",
                "ruby_lit_uni",
                unique_bigrams,
                base_floor=50.0,
                span=100.0,
                term_count=term_count,
                as_phrases=True,
            )
    if 2 <= len(unigrams) <= 6 and (
        non_ascii_chars := [ch for ch in dict.fromkeys(unigrams) if not ch.isascii()]
    ):
        _append_partial_tier(
            branches,
            schema,
            "lit_uni",
            "ruby_lit_uni",
            non_ascii_chars,
            base_floor=0.0,
            span=30.0,
            term_count=term_count,
        )
    return _disjunction_max(branches)


def _build_en_fuzzy_term_query(
    index: tantivy.Index, schema: Schema, term: str, term_count: int
) -> Query | None:
    branches = _unquoted_exact_branches(schema, term, term_count, locale="EN")
    stripped_term = _POSSESSIVE_S_RE.sub("", term)
    stem_input = tokenize_stem_input(stripped_term)
    words = list(dict.fromkeys(stem_input.split())) if stem_input else []

    def _stem_word_query(field_name: str, word: str) -> Query:
        return index.parse_query_lenient(word, [field_name])[0]

    def _stem_query(field_name: str, target_words: Sequence[str]) -> Query:
        return _combine_queries(
            [_stem_word_query(field_name, word) for word in target_words], Occur.Must
        )

    def _fuzzy_word_query(field_name: str, word: str) -> Query:
        stem_q = _stem_word_query(field_name, word)
        stem = en_stem_word(word)
        if len(stem) < 4:
            return stem_q
        fuzzy_q = Query.fuzzy_term_query(
            schema, field_name, stem, distance=1, transposition_cost_one=True, prefix=True
        )
        return _disjunction_max([stem_q, fuzzy_q]) or stem_q

    def _fuzzy_and_query(field_name: str, target_words: Sequence[str]) -> Query:
        return _combine_queries(
            [_fuzzy_word_query(field_name, word) for word in target_words], Occur.Must
        )

    if words:
        word_boost = _STRONG_BM25 / (term_count * len(words))
        _append_tier_pair(
            branches,
            _stem_query("value_stem", words),
            _stem_query("ruby_stem", words),
            ruby_floor=530.0 / term_count,
            base_floor=500.0 / term_count,
            bm25_boost=word_boost,
        )
        if any(len(en_stem_word(word)) >= 4 for word in words):
            unique_bigrams = list(dict.fromkeys(tok.tokenize_bigram(stripped_term)))
            for stem_field, bi_field, floor, scale in (
                ("ruby_stem", "ruby_lit_bi", 380.0 / term_count, _RUBY_SCALE),
                ("value_stem", "lit_bi", 350.0 / term_count, 1.0),
            ):
                clauses: list[tuple[Occur, Query]] = [
                    (
                        Occur.Must,
                        Query.boost_query(_fuzzy_and_query(stem_field, words), word_boost * scale),
                    ),
                    (Occur.Should, Query.const_score_query(Query.all_query(), floor)),
                ]
                if unique_bigrams:
                    tie_q = _combine_queries(
                        [Query.term_query(schema, bi_field, bi) for bi in unique_bigrams]
                    )
                    clauses.append(
                        (
                            Occur.Should,
                            Query.boost_query(
                                tie_q,
                                (_FUZZY_TIEBREAK_BM25 * scale) / (term_count * len(unique_bigrams)),
                            ),
                        )
                    )
                branches.append(Query.boolean_query(clauses))
    return _disjunction_max(branches)


def _build_fuzzy_query(index: tantivy.Index, query: FuzzyQuery, *, locale: Locale) -> Query:
    schema = index.schema
    raw_parts = parse_fuzzy_query(query.text)
    parts = [part for part in raw_parts if part.quoted or tok.tokenize_unigram(part.text)]
    if not parts:
        return Query.empty_query()
    term_count = len(parts)
    term_queries: list[Query] = []
    for part in parts:
        if part.quoted:
            sub_query: Query | None = (
                _disjunction_max(
                    _literal_exact_branches(schema, part.text, 1.0 / term_count, locale=locale)
                )
                or Query.empty_query()
            )
        elif locale == "CHS":
            sub_query = _build_chs_fuzzy_term_query(schema, part.text, term_count)
        else:
            sub_query = _build_en_fuzzy_term_query(index, schema, part.text, term_count)
        if sub_query is not None:
            term_queries.append(sub_query)
    if not term_queries:
        return Query.empty_query()
    core_query = _combine_queries(
        term_queries, Occur.Must if query.operator == "and" else Occur.Should
    )

    joined_parts = " ".join(part.text for part in parts)
    phrase_candidates = [parts[0].text] if term_count == 1 else [joined_parts]
    if (
        term_count > 1
        and locale == "CHS"
        and (adjacent_parts := "".join(part.text for part in parts)) != joined_parts
    ):
        phrase_candidates.append(adjacent_parts)
    raw_stripped = query.text.strip()
    if len(parts) < len(raw_parts) and '"' not in raw_stripped:
        hash_candidates, span_candidates = (
            [raw_stripped],
            list(dict.fromkeys([*phrase_candidates, raw_stripped])),
        )
    else:
        hash_candidates = span_candidates = phrase_candidates

    def _expand_apostrophes(candidates: Sequence[str]) -> list[str]:
        expanded: list[str] = []
        for candidate in candidates:
            expanded.append(candidate)
            if "\u2019" in candidate:
                expanded.append(candidate.replace("\u2019", "'"))
        return list(dict.fromkeys(expanded))

    hash_candidates = _expand_apostrophes(hash_candidates)
    span_candidates = _expand_apostrophes(span_candidates)

    bonuses: list[Query] = []
    for candidate in hash_candidates:
        _add_exact_match_branches(bonuses, schema, candidate, 1.0, locale=locale)
    for candidate in span_candidates:
        for field_prefix, floor in (("ruby_", 6_300.0), ("", 6_000.0)):
            if (
                starts_with := _literal_starts_with_query(
                    schema, field_prefix, candidate, locale=locale
                )
            ) is not None:
                bonuses.append(Query.const_score_query(starts_with[0], floor))
        if term_count >= 2:
            for field_prefix, floor in (("ruby_", 2_650.0), ("", 2_500.0)):
                if (
                    sub_match := _literal_substring_query(
                        schema, field_prefix, candidate, locale=locale
                    )
                ) is not None:
                    bonuses.append(Query.const_score_query(sub_match[0], floor))
    bonus_query = _disjunction_max(bonuses)
    return (
        core_query
        if bonus_query is None
        else Query.boolean_query([(Occur.Must, core_query), (Occur.Should, bonus_query)])
    )


def _term_set_filter(schema: Schema, field_name: str, values: Sequence[str]) -> tuple[Occur, Query]:
    return _zero_score_must(
        _combine_queries([Query.term_query(schema, field_name, val) for val in values])
    )


def _sources_filter(schema: Schema, text_sources: Sequence[str]) -> tuple[Occur, Query] | None:
    unique_sources = list(dict.fromkeys(text_sources))
    return (
        _term_set_filter(schema, "text_source", unique_sources)
        if 1 <= len(unique_sources) < 3
        else None
    )


def _build_text_query(index: tantivy.Index, query: TextQuery | None, locale: Locale) -> Query:
    if query is None:
        return Query.all_query()
    if isinstance(query, ExactQuery):
        if query.case_sensitive and locale == "CHS":
            raise ValueError("case_sensitive=True is only supported for locale='EN'")
        return _compile_exact_expr(
            index.schema, query.expr, 1.0, locale=locale, case_sensitive=query.case_sensitive
        )
    return _build_fuzzy_query(index, query, locale=locale)


def build_search_query(
    index: tantivy.Index,
    query: TextQuery | None,
    resolved_filter: _ResolvedTextFilter,
    *,
    locale: Locale,
    changelog_scope_token: str | None = None,
) -> Query:
    schema = index.schema
    base_query = _build_text_query(index, query, locale)
    is_beta = resolved_filter.channel == "BETA"
    channel_prefix = "beta" if is_beta else "rel"
    scope = (
        ("latest_beta" if is_beta else "latest_rel")
        if not resolved_filter.include_history
        else (None if is_beta else "has_rel")
    )
    term_filters = (
        ("scopes", scope),
        ("changelog_scopes", changelog_scope_token),
        (
            "excel_scopes",
            f"{channel_prefix}:{resolved_filter.excel_filename}"
            if resolved_filter.excel_filename is not None
            else None,
        ),
        (
            "talk_role_scopes",
            f"{channel_prefix}:{resolved_filter.talk_role_id}"
            if resolved_filter.talk_role_id is not None
            else None,
        ),
        (
            "collection_scopes",
            f"{channel_prefix}:{resolved_filter.collection_id}"
            if resolved_filter.collection_id is not None
            else None,
        ),
        (
            "chapter_scopes",
            f"{channel_prefix}:{resolved_filter.chapter_id}"
            if resolved_filter.chapter_id is not None
            else None,
        ),
        (
            "activity_scopes",
            f"{channel_prefix}:{resolved_filter.activity_id}"
            if resolved_filter.activity_id is not None
            else None,
        ),
    )
    clauses = [
        _zero_score_must(Query.term_query(schema, field_name, val))
        for field_name, val in term_filters
        if val is not None
    ]
    if resolved_filter.speaker_ids is not None:
        clauses.append(
            _zero_score_must(
                _combine_queries(
                    [
                        Query.term_query(schema, "speaker_scopes", f"{channel_prefix}:{sid}")
                        for sid in resolved_filter.speaker_ids
                    ]
                )
            )
        )
    if (source_clause := _sources_filter(schema, resolved_filter.text_sources)) is not None:
        clauses.append(source_clause)
    if (
        resolved_filter.first_seen_min_code is not None
        or resolved_filter.first_seen_max_code is not None
    ):
        use_inverted = resolved_filter.first_seen_kind != "value"
        field_name = (
            _PAIR_FIRST_SEEN_FIELDS[(resolved_filter.include_history, is_beta)]
            if use_inverted
            else "value_first_seen_code"
        )
        range_query = Query.range_query(
            schema,
            field_name,
            FieldType.Unsigned,
            resolved_filter.first_seen_min_code,
            resolved_filter.first_seen_max_code,
            include_lower=True,
            include_upper=True,
            use_inverted_index=use_inverted,
        )
        clauses.append(_zero_score_must(range_query))
    if resolved_filter.ref_kinds:
        clauses.append(
            _term_set_filter(
                schema,
                "ref_scopes",
                [f"{channel_prefix}:{ref_kind}" for ref_kind in resolved_filter.ref_kinds],
            )
        )
    return Query.boolean_query([(Occur.Must, base_query), *clauses]) if clauses else base_query


def build_old_changelog_query(
    index: tantivy.Index,
    query: TextQuery | None,
    resolved_filter: _ResolvedTextFilter,
    *,
    locale: Locale,
) -> Query:
    schema = index.schema
    clauses = [
        (Occur.Must, _build_text_query(index, query, locale)),
        _zero_score_must(
            Query.term_query(
                schema, "changelog_scopes", f"{resolved_filter.channel.lower()}:modified_old"
            )
        ),
    ]
    if (source_clause := _sources_filter(schema, resolved_filter.text_sources)) is not None:
        clauses.append(source_clause)
    return Query.boolean_query(clauses)


def build_changelog_scope_query(schema: Schema, *, channel: Channel, scope: str) -> Query:
    return Query.term_query(schema, "changelog_scopes", f"{channel.lower()}:{scope}")
