from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from typing import Literal, cast

import msgspec

from homodgcat.core.types import Locale

DiffOp = Literal["equal", "insert", "delete"]
_EN_TOKEN_RE = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*|\s+|[^\s]")
_WORD_CHAR_RE = re.compile(r"[^\W_]")
_NON_WS_RE = re.compile(r"\S")
_SHORT_LINE_MAX_CHARS: dict[Locale, int] = {"CHS": 12, "EN": 40}


class InlineDiffSegment(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    op: DiffOp
    text: str


class _TextBlock(msgspec.Struct, frozen=True, kw_only=True, gc=False, tag_field="kind"):
    text: str


class DiffEqualBlock(_TextBlock, frozen=True, kw_only=True, tag="equal"):
    pass


class DiffDeleteBlock(_TextBlock, frozen=True, kw_only=True, tag="delete"):
    pass


class DiffInsertBlock(_TextBlock, frozen=True, kw_only=True, tag="insert"):
    pass


class DiffReplaceBlock(
    msgspec.Struct, frozen=True, kw_only=True, gc=False, tag="replace", tag_field="kind"
):
    segments: list[InlineDiffSegment]


DiffBlock = DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock | DiffReplaceBlock
_DIFF_ENCODER = msgspec.json.Encoder()
_DIFF_DECODER = msgspec.json.Decoder(list[DiffBlock])


def encode_diff_json(blocks: Sequence[DiffBlock]) -> str:
    return _DIFF_ENCODER.encode(blocks).decode("utf-8") if blocks else ""


def decode_diff_json(diff_json: str) -> list[DiffBlock]:
    return _DIFF_DECODER.decode(diff_json) if diff_json else []


def _to_units(text: str, locale: Locale) -> str | list[str]:
    return text if locale == "CHS" else cast("list[str]", _EN_TOKEN_RE.findall(text))


def _ratio_if_above(matcher: difflib.SequenceMatcher[str], min_ratio: float) -> float | None:
    if min_ratio == 0.0:
        return 1.0 if matcher.quick_ratio() > 0.0 else None
    if (
        matcher.real_quick_ratio() < min_ratio
        or matcher.quick_ratio() < min_ratio
        or (ratio := matcher.ratio()) < min_ratio
    ):
        return None
    return ratio


def _inline_replace(
    old_line: str,
    new_line: str,
    old_u: str | list[str],
    new_u: str | list[str],
    locale: Locale,
    min_ratio: float,
) -> tuple[float, list[InlineDiffSegment]] | None:
    if locale == "EN" and min_ratio > 0.0:
        old_s = [t for t in old_u if not t.isspace()]
        new_s = [t for t in new_u if not t.isspace()]
        if not old_s or not new_s:
            return None
        matcher = difflib.SequenceMatcher(None, old_s, new_s, autojunk=False)
        if (ratio := _ratio_if_above(matcher, min_ratio)) is None:
            return None
        if len(old_s) != len(old_u) or len(new_s) != len(new_u):
            matcher = difflib.SequenceMatcher(None, old_u, new_u, autojunk=False)
    else:
        matcher = difflib.SequenceMatcher(None, old_u, new_u, autojunk=False)
        if (ratio := _ratio_if_above(matcher, min_ratio)) is None:
            return None
    segments: list[InlineDiffSegment] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_s_t = old_u[i1:i2] if isinstance(old_u, str) else "".join(old_u[i1:i2])
        new_s_t = new_u[j1:j2] if isinstance(new_u, str) else "".join(new_u[j1:j2])
        pairs: tuple[tuple[DiffOp, str], ...] = (
            (("equal", new_s_t),) if tag == "equal" else (("delete", old_s_t), ("insert", new_s_t))
        )
        for op, text in pairs:
            if not text:
                continue
            if segments and segments[-1].op == op:
                segments[-1] = InlineDiffSegment(op=op, text=segments[-1].text + text)
            else:
                segments.append(InlineDiffSegment(op=op, text=text))
    target_re = (
        _WORD_CHAR_RE
        if _WORD_CHAR_RE.search(old_line) or _WORD_CHAR_RE.search(new_line)
        else _NON_WS_RE
    )
    return (
        (ratio, segments)
        if any(s.op == "equal" and target_re.search(s.text) for s in segments)
        else None
    )


def _diff_line_pair(old_line: str, new_line: str, locale: Locale) -> list[DiffBlock]:
    if old_line == new_line:
        return [DiffEqualBlock(text=new_line)]
    if old_line and new_line:
        is_short = max(len(old_line), len(new_line)) <= _SHORT_LINE_MAX_CHARS[locale]
        min_ratio = (0.20 if locale == "CHS" else 0.0) if is_short else 0.30
        if hit := _inline_replace(
            old_line,
            new_line,
            _to_units(old_line, locale),
            _to_units(new_line, locale),
            locale,
            min_ratio,
        ):
            return [DiffReplaceBlock(segments=hit[1])]
    return [DiffDeleteBlock(text=old_line), DiffInsertBlock(text=new_line)]


def _align_unequal(old_slice: list[str], new_slice: list[str], locale: Locale) -> list[DiffBlock]:
    old_len, new_len = len(old_slice), len(new_slice)
    if old_len * new_len > 64:
        return [
            *(DiffDeleteBlock(text=line) for line in old_slice),
            *(DiffInsertBlock(text=line) for line in new_slice),
        ]
    old_us = [_to_units(line, locale) for line in old_slice]
    new_us = [_to_units(line, locale) for line in new_slice]
    matchers = {
        (i, j): hit
        for i, (ol, ou) in enumerate(zip(old_slice, old_us, strict=True))
        if ou
        for j, (nl, nu) in enumerate(zip(new_slice, new_us, strict=True))
        if nu and (hit := _inline_replace(ol, nl, ou, nu, locale, 0.45)) is not None
    }
    dp: list[list[tuple[float, int]]] = [[(0.0, 0)] * (new_len + 1) for _ in range(old_len + 1)]
    for i in range(old_len - 1, -1, -1):
        for j in range(new_len - 1, -1, -1):
            cands = [(dp[i + 1][j][0], 1), (dp[i][j + 1][0], 2)]
            if hit := matchers.get((i, j)):
                cands.append((hit[0] + dp[i + 1][j + 1][0], 3))
            dp[i][j] = max(cands, key=lambda item: item[0])
    blocks: list[DiffBlock] = []
    i = j = old_cur = new_cur = 0
    while i < old_len and j < new_len:
        action = dp[i][j][1]
        if action == 3:
            blocks.extend(DiffDeleteBlock(text=line) for line in old_slice[old_cur:i])
            blocks.extend(DiffInsertBlock(text=line) for line in new_slice[new_cur:j])
            blocks.append(DiffReplaceBlock(segments=matchers[(i, j)][1]))
            i, j, old_cur, new_cur = i + 1, j + 1, i + 1, j + 1
        elif action == 1:
            i += 1
        else:
            j += 1
    blocks.extend(DiffDeleteBlock(text=line) for line in old_slice[old_cur:])
    blocks.extend(DiffInsertBlock(text=line) for line in new_slice[new_cur:])
    return blocks


def compute_diff_blocks(old_text: str, new_text: str, *, locale: Locale = "CHS") -> list[DiffBlock]:
    if not old_text and not new_text:
        return []
    if not old_text or not new_text or old_text == new_text:
        cls = (
            DiffEqualBlock
            if old_text == new_text
            else DiffInsertBlock
            if not old_text
            else DiffDeleteBlock
        )
        return [cls(text=line) for line in (new_text or old_text).split("\n")]
    if "\n" not in old_text and "\n" not in new_text:
        return _diff_line_pair(old_text, new_text, locale)
    old_lines, new_lines = old_text.split("\n"), new_text.split("\n")
    blocks: list[DiffBlock] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            blocks.extend(DiffEqualBlock(text=line) for line in new_lines[j1:j2])
        elif tag == "delete":
            blocks.extend(DiffDeleteBlock(text=line) for line in old_lines[i1:i2])
        elif tag == "insert":
            blocks.extend(DiffInsertBlock(text=line) for line in new_lines[j1:j2])
        elif i2 - i1 == j2 - j1:
            for ol, nl in zip(old_lines[i1:i2], new_lines[j1:j2], strict=True):
                blocks.extend(_diff_line_pair(ol, nl, locale))
        else:
            blocks.extend(_align_unequal(old_lines[i1:i2], new_lines[j1:j2], locale))
    return blocks
