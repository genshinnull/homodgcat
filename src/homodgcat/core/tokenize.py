from __future__ import annotations

import importlib.util
import operator
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple, cast

import msgspec

_SEGMENT_RE = re.compile(r"[^\W_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_SENTINEL_RE = re.compile(r"[\x01-\x07\x1f]")
_FUZZY_QUERY_RE = re.compile(r'"([^"]*)"|([^"\s]+)')
_ADD = operator.add

MAX_SEARCH_QUERY_CHARS = 256
MAX_EXACT_TERMS = 32
MAX_EXACT_DEPTH = 6
LITERAL_START_PREFIX = "\x04"
LITERAL_END_SUFFIX = "\x07"

_LITERAL_WHITESPACE_TABLE = str.maketrans(" \n\t\r\x0c", "\x01\x02\x03\x05\x06")
_ASCII_NON_ALNUM = {cp: " " for cp in range(128) if not (48 <= cp <= 57 or 97 <= cp <= 122)}
_TONE_STRIP_TABLE = str.maketrans("āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜüńňǹḿ", "aaaaeeeeiiiioooouuuuvvvvvnnnm")


def _load_pinyin_dict() -> dict[str, str]:
    spec = importlib.util.find_spec("pypinyin")
    if spec is None or not spec.submodule_search_locations:
        msg = "pypinyin package is not installed"
        raise ModuleNotFoundError(msg)
    for location in spec.submodule_search_locations:
        dict_path = Path(location) / "pinyin_dict.json"
        if dict_path.is_file():
            return msgspec.json.decode(dict_path.read_bytes(), type=dict[str, str])
    msg = f"pinyin_dict.json not found in {list(spec.submodule_search_locations)!r}"
    raise FileNotFoundError(msg)


_chs_alpha_table_cache: dict[int, str] = {}


def _chs_alpha_table() -> dict[int, str]:
    if _chs_alpha_table_cache:
        return _chs_alpha_table_cache
    for codepoint_str, raw in _load_pinyin_dict().items():
        pinyin = raw.split(",", 1)[0].translate(_TONE_STRIP_TABLE).lower()
        if pinyin:
            _chs_alpha_table_cache[int(codepoint_str)] = pinyin
    return _chs_alpha_table_cache


class FuzzyQueryPart(NamedTuple):
    text: str
    quoted: bool


def normalize_for_search(text: str) -> str:
    if text.isascii() or unicodedata.is_normalized("NFKC", text):
        return text.lower()
    return unicodedata.normalize("NFKC", text).lower()


def _prepare_literal(text: str, *, case_sensitive: bool = False) -> str | None:
    if not text or _SENTINEL_RE.search(text):
        return None
    return (text if case_sensitive else text.lower()).translate(_LITERAL_WHITESPACE_TABLE)


def tokenize_literal(text: str, *, case_sensitive: bool = False) -> tuple[str, str]:
    if not text:
        return "", ""
    escaped = (text if case_sensitive else text.lower()).translate(_LITERAL_WHITESPACE_TABLE)
    start_token = f"{LITERAL_START_PREFIX}{escaped[0]}"
    end_token = f"{escaped[-1]}{LITERAL_END_SUFFIX}"
    if len(escaped) == 1:
        return f"{start_token} {end_token}", escaped
    bigrams = f"{start_token} {' '.join(map(_ADD, escaped, escaped[1:], strict=False))} {end_token}"
    return bigrams, " ".join(dict.fromkeys(escaped))


def tokenize_literal_pair(text: str) -> tuple[str, str, str, str]:
    if not text:
        return "", "", "", ""
    escaped = text.translate(_LITERAL_WHITESPACE_TABLE)
    if len(escaped) == 1:
        bigrams_cs = f"{LITERAL_START_PREFIX}{escaped} {escaped}{LITERAL_END_SUFFIX}"
        lowered = escaped.lower()
        if lowered == escaped:
            return bigrams_cs, escaped, bigrams_cs, escaped
        if len(lowered) == 1:
            return (
                f"{LITERAL_START_PREFIX}{lowered} {lowered}{LITERAL_END_SUFFIX}",
                lowered,
                bigrams_cs,
                escaped,
            )
        bigrams_ci = (
            f"{LITERAL_START_PREFIX}{lowered[0]} "
            f"{' '.join(map(_ADD, lowered, lowered[1:], strict=False))} "
            f"{lowered[-1]}{LITERAL_END_SUFFIX}"
        )
        return bigrams_ci, " ".join(dict.fromkeys(lowered)), bigrams_cs, escaped
    bigrams_cs = (
        f"{LITERAL_START_PREFIX}{escaped[0]} "
        f"{' '.join(map(_ADD, escaped, escaped[1:], strict=False))} "
        f"{escaped[-1]}{LITERAL_END_SUFFIX}"
    )
    uniq_cs = dict.fromkeys(escaped)
    unigrams_cs = " ".join(uniq_cs)
    lowered = escaped.lower()
    if lowered == escaped:
        return bigrams_cs, unigrams_cs, bigrams_cs, unigrams_cs
    if len(lowered) == len(escaped) and "\u03a3" not in escaped:
        bigrams_ci = bigrams_cs.lower()
        unigrams_ci = " ".join(dict.fromkeys("".join(uniq_cs).lower()))
        return bigrams_ci, unigrams_ci, bigrams_cs, unigrams_cs
    bigrams_ci = (
        f"{LITERAL_START_PREFIX}{lowered[0]} "
        f"{' '.join(map(_ADD, lowered, lowered[1:], strict=False))} "
        f"{lowered[-1]}{LITERAL_END_SUFFIX}"
    )
    return bigrams_ci, " ".join(dict.fromkeys(lowered)), bigrams_cs, unigrams_cs


def tokenize_literal_unigrams(text: str) -> str:
    if not text:
        return ""
    escaped = text.lower().translate(_LITERAL_WHITESPACE_TABLE)
    return (
        f"{LITERAL_START_PREFIX}{escaped[0]} {' '.join(escaped)} {escaped[-1]}{LITERAL_END_SUFFIX}"
    )


def literal_bigram_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    escaped = _prepare_literal(text, case_sensitive=case_sensitive)
    return (
        list(map(_ADD, escaped, escaped[1:], strict=False)) if escaped and len(escaped) >= 2 else []
    )


def literal_unigram_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    escaped = _prepare_literal(text, case_sensitive=case_sensitive)
    return list(escaped) if escaped else []


def literal_starts_with_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    if not (escaped := _prepare_literal(text, case_sensitive=case_sensitive)):
        return []
    start_token = f"{LITERAL_START_PREFIX}{escaped[0]}"
    return (
        [start_token]
        if len(escaped) == 1
        else [start_token, *map(_ADD, escaped, escaped[1:], strict=False)]
    )


def literal_exact_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    if not text.strip() or not (escaped := _prepare_literal(text, case_sensitive=case_sensitive)):
        return []
    start_token = f"{LITERAL_START_PREFIX}{escaped[0]}"
    end_token = f"{escaped[-1]}{LITERAL_END_SUFFIX}"
    return (
        [start_token, end_token]
        if len(escaped) == 1
        else [start_token, *map(_ADD, escaped, escaped[1:], strict=False), end_token]
    )


def literal_unigram_starts_with_tokens(text: str) -> list[tuple[int, str]]:
    if not (escaped := _prepare_literal(text)):
        return []
    start_token = f"{LITERAL_START_PREFIX}{escaped[0]}"
    if len(escaped) == 1:
        return [(0, start_token)]
    return [(0, start_token), *((idx + 1, ch) for idx, ch in enumerate(escaped[1:], start=1))]


def literal_unigram_exact_tokens(text: str) -> list[tuple[int, str]]:
    if not text.strip() or not (escaped := _prepare_literal(text)):
        return []
    start_token = f"{LITERAL_START_PREFIX}{escaped[0]}"
    end_token = f"{escaped[-1]}{LITERAL_END_SUFFIX}"
    if len(escaped) <= 2:
        return [(0, start_token), (len(escaped) + 1, end_token)]
    return [
        (0, start_token),
        *((idx + 1, ch) for idx, ch in enumerate(escaped[1:-1], start=1)),
        (len(escaped) + 1, end_token),
    ]


def parse_fuzzy_query(text: str) -> list[FuzzyQueryPart]:
    return [
        FuzzyQueryPart(match.group(1), True)
        if match.group(1) is not None
        else FuzzyQueryPart(match.group(2), False)
        for match in _FUZZY_QUERY_RE.finditer(text)
        if match.group(1) is None or match.group(1).strip()
    ]


def has_cjk(text: str) -> bool:
    return _CJK_RE.search(text) is not None


def chs_alpha_sort_key(text: str, max_chars: int = 32) -> str:
    return normalize_for_search(text)[:max_chars].translate(_chs_alpha_table())


def tokenize_bigram(text: str) -> list[str]:
    return [
        token
        for segment in _SEGMENT_RE.findall(normalize_for_search(text))
        if len(segment) >= 2
        for token in map(_ADD, segment, segment[1:], strict=False)
    ]


def tokenize_unigram(text: str) -> list[str]:
    return [char for segment in _SEGMENT_RE.findall(normalize_for_search(text)) for char in segment]


def tokenize_stem_input(text: str) -> str:
    normalized = text.lower() if text.isascii() else normalize_for_search(text)
    if normalized.isascii():
        return " ".join(normalized.translate(_ASCII_NON_ALNUM).split())
    return " ".join(cast("list[str]", _SEGMENT_RE.findall(normalized)))
