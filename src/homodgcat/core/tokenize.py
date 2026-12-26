from __future__ import annotations

import functools
import importlib.util
import operator
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple

import msgspec

_SEGMENT_RE = re.compile(r"[^\W_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_SENTINEL_RE, _FUZZY_RE = re.compile(r"[\x01-\x07\x1f]"), re.compile(r'"([^"]*)"|([^"\s]+)')
_ADD = operator.add
MAX_SEARCH_QUERY_CHARS, MAX_EXACT_TERMS, MAX_EXACT_DEPTH = 256, 32, 6
LITERAL_START_PREFIX, LITERAL_END_SUFFIX = "\x04", "\x07"
_LITERAL_WS_TABLE = str.maketrans(" \n\t\r\x0c", "\x01\x02\x03\x05\x06")
_LITERAL_WS_BYTES = bytes.maketrans(b" \n\t\r\x0c", b"\x01\x02\x03\x05\x06")
_ASCII_SPACE_TEMPLATE = b" " * (3 * 4096 + 2)
_UTF16_SPACE_TEMPLATE = " ".encode("utf-16-le") * (3 * 4096 + 2)
_ASCII_NON_ALNUM = {cp: " " for cp in range(128) if not (48 <= cp <= 57 or 97 <= cp <= 122)}
_ASCII_STEM_TABLE = {**_ASCII_NON_ALNUM, **{cp: chr(cp + 32) for cp in range(65, 91)}}
_TONE_STRIP = str.maketrans("āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜüńňǹḿ", "aaaaeeeeiiiioooouuuuvvvvvnnnm")
_chs_alpha_cache: dict[int, str] = {}


def _chs_alpha_table() -> dict[int, str]:
    if not _chs_alpha_cache:
        spec = importlib.util.find_spec("pypinyin")
        if spec is None or not spec.submodule_search_locations:
            raise ModuleNotFoundError("pypinyin package is not installed")
        locs = list(spec.submodule_search_locations)
        dp = next((p for loc in locs if (p := Path(loc) / "pinyin_dict.json").is_file()), None)
        if dp is None:
            raise FileNotFoundError(f"pinyin_dict.json not found in {locs!r}")
        for cp_s, raw in msgspec.json.decode(dp.read_bytes(), type=dict[str, str]).items():
            if py := raw.split(",", 1)[0].translate(_TONE_STRIP).lower():
                _chs_alpha_cache[int(cp_s)] = py
    return _chs_alpha_cache


class FuzzyQueryPart(NamedTuple):
    text: str
    quoted: bool


def normalize_for_search(text: str) -> str:
    if text.isascii() or unicodedata.is_normalized("NFKC", text):
        return text.lower()
    return unicodedata.normalize("NFKC", text).lower()


def _prep(text: str, *, case_sensitive: bool = False, nonblank: bool = False) -> str | None:
    if not text or (nonblank and not text.strip()) or _SENTINEL_RE.search(text):
        return None
    return (text if case_sensitive else text.lower()).translate(_LITERAL_WS_TABLE)


def _bigrams(e: str) -> list[str]:
    return list(map(_ADD, e, e[1:], strict=False))


def _lit_bi_str(e: str) -> str:
    s, t = f"{LITERAL_START_PREFIX}{e[0]}", f"{e[-1]}{LITERAL_END_SUFFIX}"
    return f"{s} {t}" if len(e) == 1 else f"{s} {' '.join(_bigrams(e))} {t}"


def _fast_lit_bi(raw: bytes, n: int, *, wide: bool) -> str:
    sz = 3 * n + 2
    tmpl, step, fmt = (_UTF16_SPACE_TEMPLATE, 2, "H") if wide else (_ASCII_SPACE_TEMPLATE, 1, "B")
    buf = bytearray(tmpl[: sz * step] if sz * step <= len(tmpl) else tmpl[:step] * sz)
    with memoryview(raw).cast(fmt) as src, memoryview(buf).cast(fmt) as dst:
        dst[0], dst[-1] = 4, 7
        dst[1 : 3 * n : 3] = dst[3 : 3 * n + 1 : 3] = src
    return buf.decode("utf-16-le" if wide else "ascii")


def tokenize_literal(text: str, *, case_sensitive: bool = False) -> tuple[str, str]:
    if not text:
        return "", ""
    e = (text if case_sensitive else text.lower()).translate(_LITERAL_WS_TABLE)
    return _lit_bi_str(e), " ".join(dict.fromkeys(e))


def tokenize_literal_pair(text: str) -> tuple[str, str, str, str]:
    if not text:
        return "", "", "", ""
    if text.isascii():
        raw = text.encode("ascii").translate(_LITERAL_WS_BYTES)
        bi_cs, uniq_b = _fast_lit_bi(raw, len(raw), wide=False), bytes(dict.fromkeys(raw))
        uni_cs, low_u = " ".join(uniq_b.decode("ascii")), uniq_b.lower()
        if low_u == uniq_b:
            return bi_cs, uni_cs, bi_cs, uni_cs
        return bi_cs.lower(), " ".join(bytes(dict.fromkeys(low_u)).decode("ascii")), bi_cs, uni_cs
    e = text.translate(_LITERAL_WS_TABLE)
    n, r16 = len(e), e.encode("utf-16-le")
    bi_cs = _fast_lit_bi(r16, n, wide=True) if len(r16) == 2 * n else _lit_bi_str(e)
    uniq = dict.fromkeys(e)
    uni_cs, low = " ".join(uniq), e.lower()
    if low == e:
        return bi_cs, uni_cs, bi_cs, uni_cs
    if len(low) == n and "\u03a3" not in e:
        return bi_cs.lower(), " ".join(dict.fromkeys("".join(uniq).lower())), bi_cs, uni_cs
    return _lit_bi_str(low), " ".join(dict.fromkeys(low)), bi_cs, uni_cs


def tokenize_literal_unigrams(text: str) -> str:
    if not text:
        return ""
    e = text.lower().translate(_LITERAL_WS_TABLE)
    return f"{LITERAL_START_PREFIX}{e[0]} {' '.join(e)} {e[-1]}{LITERAL_END_SUFFIX}"


def _lit_toks(
    text: str, *, case_sensitive: bool = False, start: bool = False, end: bool = False
) -> list[str]:
    if not (e := _prep(text, case_sensitive=case_sensitive, nonblank=end)):
        return []
    head = [f"{LITERAL_START_PREFIX}{e[0]}"] if start else []
    tail = [f"{e[-1]}{LITERAL_END_SUFFIX}"] if end else []
    return [*head, *_bigrams(e), *tail]


def literal_unigram_tokens(text: str, *, case_sensitive: bool = False) -> list[str]:
    return list(e) if (e := _prep(text, case_sensitive=case_sensitive)) else []


def _lit_uni_pos(text: str, *, exact: bool) -> list[tuple[int, str]]:
    if not (e := _prep(text, nonblank=exact)):
        return []
    mid = e[1:-1] if exact else e[1:]
    tail = [(len(e) + 1, f"{e[-1]}{LITERAL_END_SUFFIX}")] if exact else []
    return [(0, f"{LITERAL_START_PREFIX}{e[0]}"), *enumerate(mid, start=2), *tail]


literal_bigram_tokens = _lit_toks
literal_starts_with_tokens = functools.partial(_lit_toks, start=True)
literal_exact_tokens = functools.partial(_lit_toks, start=True, end=True)
literal_unigram_starts_with_tokens = functools.partial(_lit_uni_pos, exact=False)
literal_unigram_exact_tokens = functools.partial(_lit_uni_pos, exact=True)


def parse_fuzzy_query(text: str) -> list[FuzzyQueryPart]:
    return [
        FuzzyQueryPart(m[1] if m[1] is not None else m[2], m[1] is not None)
        for m in _FUZZY_RE.finditer(text)
        if m[1] is None or m[1].strip()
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
    toks = norm.translate(_ASCII_NON_ALNUM).split() if norm.isascii() else _SEGMENT_RE.findall(norm)
    return " ".join(toks)
