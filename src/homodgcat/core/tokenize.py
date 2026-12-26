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
_LITERAL_WHITESPACE_BYTES = bytes.maketrans(b" \n\t\r\x0c", b"\x01\x02\x03\x05\x06")
_ASCII_SPACE_TEMPLATE = b" " * (3 * 4096 + 2)
_UTF16_SPACE_TEMPLATE = " ".encode("utf-16-le") * (3 * 4096 + 2)
_ASCII_NON_ALNUM = {cp: " " for cp in range(128) if not (48 <= cp <= 57 or 97 <= cp <= 122)}
_ASCII_STEM_TABLE = {**_ASCII_NON_ALNUM, **{cp: chr(cp + 32) for cp in range(65, 91)}}
_TONE_STRIP_TABLE = str.maketrans("āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜüńňǹḿ", "aaaaeeeeiiiioooouuuuvvvvvnnnm")
_chs_alpha_table_cache: dict[int, str] = {}


def _chs_alpha_table() -> dict[int, str]:
    if _chs_alpha_table_cache:
        return _chs_alpha_table_cache
    spec = importlib.util.find_spec("pypinyin")
    if spec is None or not spec.submodule_search_locations:
        raise ModuleNotFoundError("pypinyin package is not installed")
    locs = list(spec.submodule_search_locations)
    dict_path = next((p for loc in locs if (p := Path(loc) / "pinyin_dict.json").is_file()), None)
    if dict_path is None:
        raise FileNotFoundError(f"pinyin_dict.json not found in {locs!r}")
    for cp_str, raw in msgspec.json.decode(dict_path.read_bytes(), type=dict[str, str]).items():
        if pinyin := raw.split(",", 1)[0].translate(_TONE_STRIP_TABLE).lower():
            _chs_alpha_table_cache[int(cp_str)] = pinyin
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


def _bigrams(escaped: str) -> list[str]:
    return list(map(_ADD, escaped, escaped[1:], strict=False))


def _literal_bigrams_str(escaped: str) -> str:
    start, end = f"{LITERAL_START_PREFIX}{escaped[0]}", f"{escaped[-1]}{LITERAL_END_SUFFIX}"
    return f"{start} {end}" if len(escaped) == 1 else f"{start} {' '.join(_bigrams(escaped))} {end}"


def tokenize_literal(text: str, *, case_sensitive: bool = False) -> tuple[str, str]:
    if not text:
        return "", ""
    escaped = (text if case_sensitive else text.lower()).translate(_LITERAL_WHITESPACE_TABLE)
    return _literal_bigrams_str(escaped), " ".join(dict.fromkeys(escaped))


def tokenize_literal_pair(text: str) -> tuple[str, str, str, str]:
    if not text:
        return "", "", "", ""
    if len(text) == 1:
        escaped = text.translate(_LITERAL_WHITESPACE_TABLE)
        bi_cs = _literal_bigrams_str(escaped)
        low = escaped.lower()
        if low == escaped:
            return bi_cs, escaped, bi_cs, escaped
        return _literal_bigrams_str(low), " ".join(dict.fromkeys(low)), bi_cs, escaped
    if text.isascii():
        raw = text.encode("ascii").translate(_LITERAL_WHITESPACE_BYTES)
        n = len(raw)
        sz = 3 * n + 2
        buf = (
            bytearray(_ASCII_SPACE_TEMPLATE[:sz])
            if sz <= len(_ASCII_SPACE_TEMPLATE)
            else bytearray(b" " * sz)
        )
        buf[0], buf[-1] = 4, 7
        buf[1 : 3 * n : 3] = raw
        buf[3 : 3 * n + 1 : 3] = raw
        bi_cs = buf.decode("ascii")
        uniq_b = bytes(dict.fromkeys(raw))
        uni_cs = " ".join(uniq_b.decode("ascii"))
        low_uniq = uniq_b.lower()
        if low_uniq == uniq_b:
            return bi_cs, uni_cs, bi_cs, uni_cs
        return (
            buf.lower().decode("ascii"),
            " ".join(bytes(dict.fromkeys(low_uniq)).decode("ascii")),
            bi_cs,
            uni_cs,
        )
    escaped = text.translate(_LITERAL_WHITESPACE_TABLE)
    n, raw16 = len(escaped), escaped.encode("utf-16-le")
    if len(raw16) == 2 * n:
        sz = 3 * n + 2
        byte_sz = 2 * sz
        buf16 = (
            bytearray(_UTF16_SPACE_TEMPLATE[:byte_sz])
            if byte_sz <= len(_UTF16_SPACE_TEMPLATE)
            else bytearray(_UTF16_SPACE_TEMPLATE[:2] * sz)
        )
        src_mv, dst_mv = memoryview(raw16).cast("H"), memoryview(buf16).cast("H")
        dst_mv[0], dst_mv[-1] = 4, 7
        dst_mv[1 : 3 * n : 3] = src_mv
        dst_mv[3 : 3 * n + 1 : 3] = src_mv
        dst_mv.release()
        src_mv.release()
        bi_cs = buf16.decode("utf-16-le")
    else:
        bi_cs = _literal_bigrams_str(escaped)
    uniq_cs = dict.fromkeys(escaped)
    uni_cs, low = " ".join(uniq_cs), escaped.lower()
    if low == escaped:
        return bi_cs, uni_cs, bi_cs, uni_cs
    if len(low) == n and "\u03a3" not in escaped:
        return bi_cs.lower(), " ".join(dict.fromkeys("".join(uniq_cs).lower())), bi_cs, uni_cs
    return _literal_bigrams_str(low), " ".join(dict.fromkeys(low)), bi_cs, uni_cs


def tokenize_literal_unigrams(text: str) -> str:
    if not text:
        return ""
    e = text.lower().translate(_LITERAL_WHITESPACE_TABLE)
    return f"{LITERAL_START_PREFIX}{e[0]} {' '.join(e)} {e[-1]}{LITERAL_END_SUFFIX}"


def literal_bigram_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    return _bigrams(e) if (e := _prepare_literal(text, case_sensitive=case_sensitive)) else []


def literal_unigram_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    return list(e) if (e := _prepare_literal(text, case_sensitive=case_sensitive)) else []


def literal_starts_with_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    if not (e := _prepare_literal(text, case_sensitive=case_sensitive)):
        return []
    return [f"{LITERAL_START_PREFIX}{e[0]}", *_bigrams(e)]


def literal_exact_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    if not text.strip() or not (e := _prepare_literal(text, case_sensitive=case_sensitive)):
        return []
    return [f"{LITERAL_START_PREFIX}{e[0]}", *_bigrams(e), f"{e[-1]}{LITERAL_END_SUFFIX}"]


def literal_unigram_starts_with_tokens(text: str) -> list[tuple[int, str]]:
    if not (e := _prepare_literal(text)):
        return []
    return [(0, f"{LITERAL_START_PREFIX}{e[0]}"), *enumerate(e[1:], start=2)]


def literal_unigram_exact_tokens(text: str) -> list[tuple[int, str]]:
    if not text.strip() or not (e := _prepare_literal(text)):
        return []
    return [
        (0, f"{LITERAL_START_PREFIX}{e[0]}"),
        *enumerate(e[1:-1], start=2),
        (len(e) + 1, f"{e[-1]}{LITERAL_END_SUFFIX}"),
    ]


def parse_fuzzy_query(text: str) -> list[FuzzyQueryPart]:
    return [
        FuzzyQueryPart(m.group(1), True)
        if m.group(1) is not None
        else FuzzyQueryPart(m.group(2), False)
        for m in _FUZZY_QUERY_RE.finditer(text)
        if m.group(1) is None or m.group(1).strip()
    ]


def has_cjk(text: str) -> bool:
    return _CJK_RE.search(text) is not None


def chs_alpha_sort_key(text: str, max_chars: int = 32) -> str:
    return normalize_for_search(text)[:max_chars].translate(_chs_alpha_table())


def tokenize_bigram(text: str) -> list[str]:
    return [tok for seg in _SEGMENT_RE.findall(normalize_for_search(text)) for tok in _bigrams(seg)]


def tokenize_unigram(text: str) -> list[str]:
    return [ch for seg in _SEGMENT_RE.findall(normalize_for_search(text)) for ch in seg]


def tokenize_stem_input(text: str) -> str:
    if text.isascii():
        return " ".join(text.translate(_ASCII_STEM_TABLE).split())
    norm = normalize_for_search(text)
    if norm.isascii():
        return " ".join(norm.translate(_ASCII_NON_ALNUM).split())
    return " ".join(cast("list[str]", _SEGMENT_RE.findall(norm)))
