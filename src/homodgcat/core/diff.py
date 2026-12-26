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


class DiffEqualBlock(_TextBlock, frozen=True, kw_only=True, gc=False, tag="equal"):
    pass


class DiffDeleteBlock(_TextBlock, frozen=True, kw_only=True, gc=False, tag="delete"):
    pass


class DiffInsertBlock(_TextBlock, frozen=True, kw_only=True, gc=False, tag="insert"):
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


def _split_units(text: str, locale: Locale) -> list[str]:
    return cast("list[str]", _EN_TOKEN_RE.findall(text)) if locale == "EN" else list(text)


def _segments(
    matcher: difflib.SequenceMatcher[str], old_seq: str | list[str], new_seq: str | list[str]
) -> list[InlineDiffSegment]:
    merged: list[InlineDiffSegment] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_str = old_seq[i1:i2] if isinstance(old_seq, str) else "".join(old_seq[i1:i2])
        new_str = new_seq[j1:j2] if isinstance(new_seq, str) else "".join(new_seq[j1:j2])
        pairs: tuple[tuple[DiffOp, str], ...] = (
            (("equal", new_str),)
            if tag == "equal"
            else (("delete", old_str),)
            if tag == "delete"
            else (("insert", new_str),)
            if tag == "insert"
            else (("delete", old_str), ("insert", new_str))
        )
        for op, text in pairs:
            if not text:
                continue
            if merged and merged[-1].op == op:
                merged[-1] = InlineDiffSegment(op=op, text=merged[-1].text + text)
            else:
                merged.append(InlineDiffSegment(op=op, text=text))
    return merged


def _has_meaningful_overlap(
    segments: Sequence[InlineDiffSegment], old_line: str, new_line: str
) -> bool:
    target_re = (
        _WORD_CHAR_RE
        if _WORD_CHAR_RE.search(old_line) is not None or _WORD_CHAR_RE.search(new_line) is not None
        else _NON_WS_RE
    )
    return any(seg.op == "equal" and target_re.search(seg.text) is not None for seg in segments)


def _line_similarity(
    old_units: Sequence[str], new_units: Sequence[str], locale: Locale, min_ratio: float
) -> tuple[float, difflib.SequenceMatcher[str]] | None:
    if locale == "EN" and min_ratio > 0.0:
        old_score = [tok for tok in old_units if not tok.isspace()]
        new_score = [tok for tok in new_units if not tok.isspace()]
        if not old_score or not new_score:
            return None
        score_matcher = difflib.SequenceMatcher(None, old_score, new_score, autojunk=False)
        if (
            score_matcher.real_quick_ratio() < min_ratio
            or score_matcher.quick_ratio() < min_ratio
            or (ratio := score_matcher.ratio()) < min_ratio
        ):
            return None
        full_matcher = (
            score_matcher
            if len(old_score) == len(old_units) and len(new_score) == len(new_units)
            else difflib.SequenceMatcher(None, old_units, new_units, autojunk=False)
        )
        return ratio, full_matcher
    matcher = difflib.SequenceMatcher(None, old_units, new_units, autojunk=False)
    if min_ratio == 0.0:
        return (1.0, matcher) if matcher.quick_ratio() > 0.0 else None
    if (
        matcher.real_quick_ratio() < min_ratio
        or matcher.quick_ratio() < min_ratio
        or (ratio := matcher.ratio()) < min_ratio
    ):
        return None
    return ratio, matcher


def _diff_line_pair(old_line: str, new_line: str, locale: Locale) -> list[DiffBlock]:
    if old_line == new_line:
        return [DiffEqualBlock(text=new_line)]
    if not old_line or not new_line:
        return [DiffDeleteBlock(text=old_line), DiffInsertBlock(text=new_line)]
    is_short = max(len(old_line), len(new_line)) <= _SHORT_LINE_MAX_CHARS[locale]
    min_ratio = (0.20 if locale == "CHS" else 0.0) if is_short else 0.30
    old_units: str | list[str] = old_line if locale == "CHS" else _split_units(old_line, locale)
    new_units: str | list[str] = new_line if locale == "CHS" else _split_units(new_line, locale)
    if (hit := _line_similarity(old_units, new_units, locale, min_ratio)) is not None and (
        _has_meaningful_overlap(
            segments := _segments(hit[1], old_units, new_units), old_line, new_line
        )
    ):
        return [DiffReplaceBlock(segments=segments)]
    return [DiffDeleteBlock(text=old_line), DiffInsertBlock(text=new_line)]


def _align_unequal(old_slice: list[str], new_slice: list[str], locale: Locale) -> list[DiffBlock]:
    old_len, new_len = len(old_slice), len(new_slice)
    if old_len * new_len > 64:
        return [
            *(DiffDeleteBlock(text=line) for line in old_slice),
            *(DiffInsertBlock(text=line) for line in new_slice),
        ]
    old_unit_lists: list[str | list[str]] = [
        line if locale == "CHS" else _split_units(line, locale) for line in old_slice
    ]
    new_unit_lists: list[str | list[str]] = [
        line if locale == "CHS" else _split_units(line, locale) for line in new_slice
    ]
    matchers: dict[tuple[int, int], tuple[float, list[InlineDiffSegment]]] = {}
    for i, old_units in enumerate(old_unit_lists):
        old_line = old_slice[i]
        for j, new_units in enumerate(new_unit_lists):
            if (
                old_units
                and new_units
                and (hit := _line_similarity(old_units, new_units, locale, 0.45)) is not None
                and _has_meaningful_overlap(
                    segments := _segments(hit[1], old_units, new_units), old_line, new_slice[j]
                )
            ):
                matchers[(i, j)] = (hit[0], segments)
    dp: list[list[tuple[float, int]]] = [[(0.0, 0)] * (new_len + 1) for _ in range(old_len + 1)]
    for i in range(old_len - 1, -1, -1):
        for j in range(new_len - 1, -1, -1):
            candidates = [(dp[i + 1][j][0], 1), (dp[i][j + 1][0], 2)]
            if hit := matchers.get((i, j)):
                candidates.append((hit[0] + dp[i + 1][j + 1][0], 3))
            dp[i][j] = max(candidates, key=lambda item: item[0])
    blocks: list[DiffBlock] = []
    i = j = old_cursor = new_cursor = 0
    while i < old_len and j < new_len:
        action = dp[i][j][1]
        if action == 3:
            blocks.extend(DiffDeleteBlock(text=old_slice[idx]) for idx in range(old_cursor, i))
            blocks.extend(DiffInsertBlock(text=new_slice[idx]) for idx in range(new_cursor, j))
            blocks.append(DiffReplaceBlock(segments=matchers[(i, j)][1]))
            i, j, old_cursor, new_cursor = i + 1, j + 1, i + 1, j + 1
        elif action == 1:
            i += 1
        else:
            j += 1
    blocks.extend(DiffDeleteBlock(text=old_slice[idx]) for idx in range(old_cursor, old_len))
    blocks.extend(DiffInsertBlock(text=new_slice[idx]) for idx in range(new_cursor, new_len))
    return blocks


def compute_diff_blocks(old_text: str, new_text: str, *, locale: Locale = "CHS") -> list[DiffBlock]:
    if not old_text and not new_text:
        return []
    if not old_text:
        return [DiffInsertBlock(text=line) for line in new_text.split("\n")]
    if not new_text:
        return [DiffDeleteBlock(text=line) for line in old_text.split("\n")]
    if old_text == new_text:
        return [DiffEqualBlock(text=line) for line in new_text.split("\n")]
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
            for old_line, new_line in zip(old_lines[i1:i2], new_lines[j1:j2], strict=True):
                blocks.extend(_diff_line_pair(old_line, new_line, locale))
        else:
            blocks.extend(_align_unequal(old_lines[i1:i2], new_lines[j1:j2], locale))
    return blocks
