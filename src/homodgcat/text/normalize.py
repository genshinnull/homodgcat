from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Literal

from homodgcat.config.models import SubstitutionTable
from homodgcat.core.ruby import RubyAnnotation, encode_ruby_annotations
from homodgcat.core.types import Locale
from homodgcat.text.models import NormalizedText

_NON_ASCII_SPECIAL_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060\r\u00a0\t<\\]")
_BRACE_TAG_RE = re.compile(
    r"\{(?:NON_BREAK_SPACE\}|SPACE\}|(?:PLAYER|MATE)AVATAR#SEXPRO\[|[MF]#|LAYOUT_"
    r"|REALNAME\[|NICKNAME\}|RUBY#|/?[Ll][Ii][Nn][Kk]|(?:\{)?[Ss][Pp][Rr][Ii][Tt][Ee])"
)
_ZERO_WIDTH_TRANS = str.maketrans(
    {"\ufeff": None, "\u200b": None, "\u200c": None, "\u200d": None, "\u2060": None, "\u00a0": " "}
)
_BRACE_MARKUP_RE = re.compile(r"\{(?:/?LINK|(?:\{)?SPRITE)", re.IGNORECASE)
_SEXPRO_TAG_RE = re.compile(r"\{(?:PLAYER|MATE)AVATAR#SEXPRO\[([^|\]]+)\|([^\]]+)\]\}")
_GENDER_PAIR_RE = re.compile(r"\{M#([^}]*)\} ?\{F#([^}]*)\}|\{F#([^}]*)\} ?\{M#([^}]*)\}")
_GENDER_SINGLE_RE = re.compile(r"\{[MF]#([^}]*)\}")
_LAYOUT_GROUP_RE = re.compile(r"(?:\{LAYOUT_[A-Z0-9_]+#[^}]*\})+")
_LAYOUT_ITEM_RE = re.compile(r"\{(LAYOUT_[A-Z0-9_]+)#([^}]*)\}")
_REALNAME_TAG_RE = re.compile(r"\{REALNAME\[ID\((\d+)\)[^\]]*\]\}")
_STRIP_MARKUP_RE = re.compile(
    r"</?(?:color|size)(?:\s*=[^>]*)?>|</?(?:i|c[1-3]|multi)>|\{/?LINK(?:#[^}]*)?\}"
    r"|\{\{SPRITE(?:_[A-Z0-9_]+)?#(?:[^{}]|\{[^{}]*\})*\}\}"
    r"|\{SPRITE(?:_[A-Z0-9_]+)?#(?:[^{}]|\{[^{}]*\})*\}"
    r"|</?(?:center|right|title|region)(?:\s+[^>]*)?>|<image\b[^>]*/?>",
    re.IGNORECASE,
)
_RUBY_TAG_RE = re.compile(r"\{RUBY#(?:\[([SD])\])?([^}]+)\}")
_WS_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[ \t]+"), " "),
    (re.compile(r" +(?=\n|$)"), ""),
    (re.compile(r"\n{3,}"), "\n\n"),
)
type _Replacers = tuple[
    Callable[[re.Match[str]], str], Callable[[re.Match[str]], str] | None, str | None
]


def _resolve_layout(match: re.Match[str]) -> str:
    pc, first = None, ""
    for item in _LAYOUT_ITEM_RE.finditer(match.group(0)):
        if (val := str(item.group(2))).strip():
            pc = val if item.group(1) == "LAYOUT_PC" else pc
            first = first or val
    return first if pc is None else pc


def _sub_offsets(
    text: str, pattern: re.Pattern[str], repl: str, offsets: list[int]
) -> tuple[str, list[int]]:
    if not (matches := list(pattern.finditer(text))):
        return text, offsets
    rlen, out, shift, idx, cnt = len(repl), list[int](), 0, 0, len(matches)
    for pos in offsets:
        while idx < cnt and matches[idx].end() <= pos:
            shift += rlen - (matches[idx].end() - matches[idx].start())
            idx += 1
        out.append(
            start + shift + min(pos - start, rlen)
            if idx < cnt and (start := matches[idx].start()) < pos
            else pos + shift
        )
    return pattern.sub(repl, text), out


def _normalize_whitespace(text: str, offsets: list[int]) -> tuple[str, list[int]]:
    if not offsets:
        if "\t" in text or "  " in text:
            text = _WS_RULES[0][0].sub(" ", text)
        if " \n" in text:
            text = _WS_RULES[1][0].sub("", text)
        if "\n\n\n" in text:
            text = _WS_RULES[2][0].sub("\n\n", text)
        return text.strip(), []
    for pattern, repl in _WS_RULES:
        text, offsets = _sub_offsets(text, pattern, repl, offsets)
    ls = text.lstrip()
    lead, final = len(text) - len(ls), ls.rstrip()
    ml = len(final)
    return final, [max(0, min(p - lead, ml)) for p in offsets]


def _replace_gender_pair(m: re.Match[str]) -> str:
    male, female = (m.group(1), m.group(2)) if m.group(1) is not None else (m.group(4), m.group(3))
    return f"{male}/{female}" if male and female else f"({s})" if (s := male or female) else ""


def find_unmapped_realname_ids(
    raw_text: str, *, locale: Locale, substitutions: SubstitutionTable
) -> tuple[str, ...]:
    if "{REALNAME[" not in raw_text:
        return ()
    return tuple(
        dict.fromkeys(
            rid
            for m in _REALNAME_TAG_RE.finditer(raw_text)
            if substitutions.realname(rid := m.group(1), locale) is None
        )
    )


def _build_replacers(
    locale: Locale,
    manual_textmap: Mapping[str, str] | None,
    substitutions: SubstitutionTable | None,
    *,
    on_unmapped: Callable[[str], None] | None = None,
) -> _Replacers:
    mget = (manual_textmap or {}).get

    def _sexpro(m: re.Match[str]) -> str:
        ka, kb = m.group(1).strip(), m.group(2).strip()
        va, vb = mget(ka), mget(kb)
        return (
            m.group(0)
            if va is None and vb is None
            else f"{ka if va is None else va}/{kb if vb is None else vb}"
        )

    if substitutions is None:
        return _sexpro, None, None

    def _realname(m: re.Match[str]) -> str:
        if (res := substitutions.realname(rid := m.group(1), locale)) is not None:
            return res
        if on_unmapped is not None:
            on_unmapped(rid)
        return m.group(0)

    return _sexpro, _realname, substitutions.nickname(locale)


def _needs_normalize(text: str) -> bool:
    if text[0].isspace() or text[-1].isspace() or "  " in text or " \n" in text or "\n\n\n" in text:
        return True
    if text.isascii():
        if "<" in text or "\\n" in text or "\r" in text or "\t" in text:
            return True
    elif _NON_ASCII_SPECIAL_RE.search(text) is not None:
        return True
    return "{" in text and (
        (text[0] == "#" and not text.startswith("##")) or _BRACE_TAG_RE.search(text) is not None
    )


def _normalize_slow(
    raw_text: str, replacers: _Replacers
) -> tuple[str, tuple[RubyAnnotation, ...], str] | None:
    sexpro_repl, realname_repl, nickname = replacers
    text = raw_text if raw_text.isascii() else raw_text.translate(_ZERO_WIDTH_TRANS)
    if text.startswith("#") and not text.startswith("##") and "{" in text:
        text = text[1:]
    if "\\n" in text:
        text = text.replace("\\n", "\n")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "{" in text:
        if "{NON_BREAK_SPACE}" in text:
            text = text.replace("{NON_BREAK_SPACE}", " ")
        if "{SPACE}" in text:
            text = text.replace("{SPACE}", " ")
        if "#SEXPRO[" in text:
            text = _SEXPRO_TAG_RE.sub(sexpro_repl, text)
        if "{M#" in text or "{F#" in text:
            text = _GENDER_SINGLE_RE.sub(
                lambda m: f"({m.group(1)})" if m.group(1) else "",
                _GENDER_PAIR_RE.sub(_replace_gender_pair, text),
            )
        if "{LAYOUT_" in text:
            text = _LAYOUT_GROUP_RE.sub(_resolve_layout, text)
        if realname_repl is not None and "{REALNAME[" in text:
            text = _REALNAME_TAG_RE.sub(realname_repl, text)
        if nickname is not None and "{NICKNAME}" in text:
            text = text.replace("{NICKNAME}", nickname)
    if "<" in text or ("{" in text and _BRACE_MARKUP_RE.search(text) is not None):
        text = _STRIP_MARKUP_RE.sub("", text)
    raw_rubies: list[tuple[int, str, Literal["S", "D"] | None]] = []
    if "{RUBY#" in text:
        parts, last_end, base_len = list[str](), 0, 0
        for m in _RUBY_TAG_RE.finditer(text):
            parts.append(chunk := text[last_end : m.start()])
            base_len += len(chunk)
            rk = m.group(1)
            raw_rubies.append(
                (base_len, m.group(2), "S" if rk == "S" else "D" if rk == "D" else None)
            )
            last_end = m.end()
        parts.append(text[last_end:])
        text = "".join(parts)
    final_text, final_offs = _normalize_whitespace(text, [o for o, _, _ in raw_rubies])
    if not final_text:
        return None
    if not raw_rubies:
        return final_text, (), ""
    rubies = tuple(
        RubyAnnotation(offset=off, text=rt, kind=rk)
        for off, (_, rt, rk) in zip(final_offs, raw_rubies, strict=True)
    )
    return final_text, rubies, encode_ruby_annotations(rubies)


def normalize_text(
    raw_text: str,
    *,
    locale: Locale,
    manual_textmap: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
) -> NormalizedText | None:
    if not raw_text:
        return None
    if not _needs_normalize(raw_text):
        return NormalizedText(text=raw_text, rubies=(), ruby_json="")
    norm = _normalize_slow(raw_text, _build_replacers(locale, manual_textmap, substitutions))
    return NormalizedText(text=norm[0], rubies=norm[1], ruby_json=norm[2]) if norm else None


def normalize_raw_textmap(
    raw_textmap: Mapping[str, str],
    *,
    locale: Locale,
    manual_textmap: Mapping[str, str] | None = None,
    substitutions: SubstitutionTable | None = None,
    strict_realnames: bool = False,
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    if not raw_textmap:
        return [], {}
    unmapped: set[str] | None = set() if (strict_realnames and substitutions is not None) else None
    repls = _build_replacers(
        locale,
        manual_textmap,
        substitutions,
        on_unmapped=unmapped.add if unmapped is not None else None,
    )
    items, rubies = list[tuple[str, str]](), dict[str, str]()
    app, needs, slow = items.append, _needs_normalize, _normalize_slow
    for tk, raw_val in raw_textmap.items():
        if not raw_val:
            continue
        if not needs(raw_val):
            app((tk, raw_val))
        elif (norm := slow(raw_val, repls)) is not None:
            app((tk, norm[0]))
            if norm[2]:
                rubies[tk] = norm[2]
    if unmapped:
        ids = ", ".join(sorted(unmapped, key=int))
        raise ValueError(
            f"Unmapped REALNAME placeholder ID(s) missing from config/substitutions.json: {ids}"
        )
    items.sort()
    return items, rubies
