from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from operator import itemgetter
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
_ZERO_WIDTH_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060\u00a0]")
_ZERO_WIDTH_TRANSLATION = str.maketrans(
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
_HORIZONTAL_WS_RE = re.compile(r"[ \t]+")
_TRAILING_LINE_SPACES_RE = re.compile(r" +(?=\n|$)")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")
type _Replacers = tuple[
    Callable[[re.Match[str]], str], Callable[[re.Match[str]], str] | None, str | None
]


def _resolve_layout(match: re.Match[str]) -> str:
    pc_value: str | None = None
    first_value = ""
    for item in _LAYOUT_ITEM_RE.finditer(match.group(0)):
        if (value := str(item.group(2))).strip():
            if item.group(1) == "LAYOUT_PC":
                pc_value = value
            if not first_value:
                first_value = value
    return pc_value if pc_value is not None else first_value


def _sub_offsets(
    text: str, pattern: re.Pattern[str], replacement: str, offsets: list[int]
) -> tuple[str, list[int]]:
    if not (matches := list(pattern.finditer(text))):
        return text, offsets
    repl_len, parts, last_end = len(replacement), list[str](), 0
    for match in matches:
        parts.extend((text[last_end : match.start()], replacement))
        last_end = match.end()
    parts.append(text[last_end:])
    out, shift, match_idx, match_count = list[int](), 0, 0, len(matches)
    for pos in offsets:
        while match_idx < match_count and matches[match_idx].end() <= pos:
            shift += repl_len - (matches[match_idx].end() - matches[match_idx].start())
            match_idx += 1
        if match_idx < match_count and matches[match_idx].start() < pos:
            start = matches[match_idx].start()
            out.append(start + shift + min(pos - start, repl_len))
        else:
            out.append(pos + shift)
    return "".join(parts), out


def _normalize_whitespace(text: str, offsets: list[int]) -> tuple[str, list[int]]:
    if not offsets:
        if "\t" in text or "  " in text:
            text = _HORIZONTAL_WS_RE.sub(" ", text)
        if " \n" in text:
            text = _TRAILING_LINE_SPACES_RE.sub("", text)
        if "\n\n\n" in text:
            text = _EXCESS_NEWLINES_RE.sub("\n\n", text)
        return text.strip(), []
    for pattern, replacement in (
        (_HORIZONTAL_WS_RE, " "),
        (_TRAILING_LINE_SPACES_RE, ""),
        (_EXCESS_NEWLINES_RE, "\n\n"),
    ):
        text, offsets = _sub_offsets(text, pattern, replacement, offsets)
    left_stripped = text.lstrip()
    leading_removed, final_text = len(text) - len(left_stripped), left_stripped.rstrip()
    max_len = len(final_text)
    return final_text, [max(0, min(pos - leading_removed, max_len)) for pos in offsets]


def _replace_gender_pair(match: re.Match[str]) -> str:
    male, female = (
        (match.group(1), match.group(2))
        if match.group(1) is not None
        else (match.group(4), match.group(3))
    )
    if male and female:
        return f"{male}/{female}"
    return f"({single})" if (single := male or female) else ""


def find_unmapped_realname_ids(
    raw_text: str,
    *,
    locale: Locale,
    substitutions: SubstitutionTable,
) -> tuple[str, ...]:
    if "{REALNAME[" not in raw_text:
        return ()
    missing: list[str] = []
    seen: set[str] = set()
    for match in _REALNAME_TAG_RE.finditer(raw_text):
        realname_id = match.group(1)
        if realname_id not in seen and substitutions.realname(realname_id, locale) is None:
            seen.add(realname_id)
            missing.append(realname_id)
    return tuple(missing)


def _build_replacers(
    locale: Locale,
    manual_textmap: Mapping[str, str] | None,
    substitutions: SubstitutionTable | None,
    *,
    on_unmapped_realname: Callable[[str], None] | None = None,
) -> _Replacers:
    manual_get = (manual_textmap or {}).get

    def _replace_sexpro(match: re.Match[str]) -> str:
        key_a, key_b = match.group(1).strip(), match.group(2).strip()
        val_a, val_b = manual_get(key_a), manual_get(key_b)
        if val_a is None and val_b is None:
            return match.group(0)
        return f"{key_a if val_a is None else val_a}/{key_b if val_b is None else val_b}"

    if substitutions is None:
        return _replace_sexpro, None, None

    def _replace_realname(match: re.Match[str]) -> str:
        realname_id = match.group(1)
        if (resolved := substitutions.realname(realname_id, locale)) is None:
            if on_unmapped_realname is not None:
                on_unmapped_realname(realname_id)
            return match.group(0)
        return resolved

    return (
        _replace_sexpro,
        _replace_realname,
        substitutions.nickname(locale),
    )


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
    text = (
        raw_text.translate(_ZERO_WIDTH_TRANSLATION)
        if not raw_text.isascii() and _ZERO_WIDTH_RE.search(raw_text) is not None
        else raw_text
    )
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
                lambda match: f"({match.group(1)})" if match.group(1) else "",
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
        for match in _RUBY_TAG_RE.finditer(text):
            chunk = text[last_end : match.start()]
            parts.append(chunk)
            base_len += len(chunk)
            raw_kind = match.group(1)
            ruby_kind: Literal["S", "D"] | None = (
                "S" if raw_kind == "S" else ("D" if raw_kind == "D" else None)
            )
            raw_rubies.append((base_len, match.group(2), ruby_kind))
            last_end = match.end()
        parts.append(text[last_end:])
        text = "".join(parts)
    final_text, final_offsets = _normalize_whitespace(text, [offset for offset, _, _ in raw_rubies])
    if not final_text:
        return None
    if not raw_rubies:
        return final_text, (), ""
    rubies = tuple(
        RubyAnnotation(offset=offset, text=ruby_text, kind=ruby_kind)
        for offset, (_, ruby_text, ruby_kind) in zip(final_offsets, raw_rubies, strict=True)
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
    normalized = _normalize_slow(raw_text, _build_replacers(locale, manual_textmap, substitutions))
    if not normalized:
        return None
    return NormalizedText(text=normalized[0], rubies=normalized[1], ruby_json=normalized[2])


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
    unmapped_realnames: set[str] | None = (
        set() if (strict_realnames and substitutions is not None) else None
    )
    replacers = _build_replacers(
        locale,
        manual_textmap,
        substitutions,
        on_unmapped_realname=unmapped_realnames.add if unmapped_realnames is not None else None,
    )
    items: list[tuple[str, str]] = []
    rubies: dict[str, str] = {}
    append_item = items.append
    non_ascii_search = _NON_ASCII_SPECIAL_RE.search
    brace_search = _BRACE_TAG_RE.search
    slow_norm = _normalize_slow
    for text_key, raw_value in raw_textmap.items():
        if not raw_value:
            continue
        needs = (
            raw_value[0].isspace()
            or raw_value[-1].isspace()
            or "  " in raw_value
            or " \n" in raw_value
            or "\n\n\n" in raw_value
            or (
                ("<" in raw_value or "\\n" in raw_value or "\r" in raw_value or "\t" in raw_value)
                if raw_value.isascii()
                else non_ascii_search(raw_value) is not None
            )
            or (
                "{" in raw_value
                and (
                    (raw_value[0] == "#" and not raw_value.startswith("##"))
                    or brace_search(raw_value) is not None
                )
            )
        )
        if not needs:
            append_item((text_key, raw_value))
        elif (normalized := slow_norm(raw_value, replacers)) is not None:
            append_item((text_key, normalized[0]))
            if normalized[2]:
                rubies[text_key] = normalized[2]
    if unmapped_realnames:
        ids = ", ".join(sorted(unmapped_realnames, key=int))
        raise ValueError(
            f"Unmapped REALNAME placeholder ID(s) missing from config/substitutions.json: {ids}"
        )
    items.sort(key=itemgetter(0))
    return items, rubies
