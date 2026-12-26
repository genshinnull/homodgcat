from __future__ import annotations

import difflib
import re
from typing import Literal, cast

import msgspec

from homodgcat.core import codec
from homodgcat.core.types import Locale

DiffOp = Literal["equal", "insert", "delete"]
_EN_TOKEN_RE = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*|\s+|[^\s]")
_WORD_RE, _NON_WS_RE = re.compile(r"[^\W_]"), re.compile(r"\S")
_SHORT_MAX: dict[Locale, int] = {"CHS": 12, "EN": 40}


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
_BLK: dict[str, type[DiffEqualBlock | DiffDeleteBlock | DiffInsertBlock]] = {
    "equal": DiffEqualBlock,
    "delete": DiffDeleteBlock,
    "insert": DiffInsertBlock,
}
encode_diff_json = codec.encode_json_nonempty
decode_diff_json = codec.make_json_decoder(list[DiffBlock], list)


def _to_units(text: str, loc: Locale) -> str | list[str]:
    return text if loc == "CHS" else cast("list[str]", _EN_TOKEN_RE.findall(text))


def _inline_replace(
    old_u: str | list[str], new_u: str | list[str], loc: Locale, min_r: float
) -> tuple[float, list[InlineDiffSegment]] | None:
    a, b = old_u, new_u
    if loc == "EN" and min_r > 0.0:
        a, b = [t for t in old_u if not t.isspace()], [t for t in new_u if not t.isspace()]
    if not a or not b:
        return None
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if min_r == 0.0:
        if m.quick_ratio() <= 0.0:
            return None
        ratio = 1.0
    elif m.real_quick_ratio() < min_r or m.quick_ratio() < min_r or (ratio := m.ratio()) < min_r:
        return None
    if len(a) != len(old_u) or len(b) != len(new_u):
        m = difflib.SequenceMatcher(None, old_u, new_u, autojunk=False)
    segs: list[InlineDiffSegment] = []
    for tag, i1, i2, j1, j2 in m.get_opcodes():
        os_ = old_u[i1:i2] if isinstance(old_u, str) else "".join(old_u[i1:i2])
        ns = new_u[j1:j2] if isinstance(new_u, str) else "".join(new_u[j1:j2])
        for op, txt in (("equal", ns),) if tag == "equal" else (("delete", os_), ("insert", ns)):
            if txt and segs and segs[-1].op == op:
                segs[-1] = InlineDiffSegment(op=op, text=segs[-1].text + txt)
            elif txt:
                segs.append(InlineDiffSegment(op=op, text=txt))
    pat = _WORD_RE if any(_WORD_RE.search(s.text) for s in segs) else _NON_WS_RE
    return (ratio, segs) if any(s.op == "equal" and pat.search(s.text) for s in segs) else None


def _del_ins(old_s: list[str], new_s: list[str]) -> list[DiffBlock]:
    return [*(DiffDeleteBlock(text=x) for x in old_s), *(DiffInsertBlock(text=x) for x in new_s)]


def _diff_line_pair(ol: str, nl: str, loc: Locale) -> list[DiffBlock]:
    if ol == nl:
        return [DiffEqualBlock(text=nl)]
    min_r = (0.20 if loc == "CHS" else 0.0) if max(len(ol), len(nl)) <= _SHORT_MAX[loc] else 0.30
    if ol and nl and (hit := _inline_replace(_to_units(ol, loc), _to_units(nl, loc), loc, min_r)):
        return [DiffReplaceBlock(segments=hit[1])]
    return [DiffDeleteBlock(text=ol), DiffInsertBlock(text=nl)]


def _align_unequal(old_s: list[str], new_s: list[str], loc: Locale) -> list[DiffBlock]:
    m, n = len(old_s), len(new_s)
    if m * n > 64:
        return _del_ins(old_s, new_s)
    ou_l, nu_l = [_to_units(x, loc) for x in old_s], [_to_units(x, loc) for x in new_s]
    hits = {
        (i, j): h
        for i, ou in enumerate(ou_l)
        for j, nu in enumerate(nu_l)
        if ou and nu and (h := _inline_replace(ou, nu, loc, 0.45)) is not None
    }
    if not hits:
        return _del_ins(old_s, new_s)
    dp = [[(0.0, 0)] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            cs = [(dp[i + 1][j][0], 1), (dp[i][j + 1][0], 2)]
            if h := hits.get((i, j)):
                cs.append((h[0] + dp[i + 1][j + 1][0], 3))
            dp[i][j] = max(cs, key=lambda x: x[0])
    out, i, j, oc, nc = list[DiffBlock](), 0, 0, 0, 0
    while i < m and j < n:
        if (act := dp[i][j][1]) == 3:
            out.extend(_del_ins(old_s[oc:i], new_s[nc:j]))
            out.append(DiffReplaceBlock(segments=hits[(i, j)][1]))
            i, j, oc, nc = i + 1, j + 1, i + 1, j + 1
        elif act == 1:
            i += 1
        else:
            j += 1
    return [*out, *_del_ins(old_s[oc:], new_s[nc:])]


def compute_diff_blocks(old_text: str, new_text: str, *, locale: Locale = "CHS") -> list[DiffBlock]:
    if not old_text and not new_text:
        return []
    if not old_text or not new_text or old_text == new_text:
        tag = "equal" if old_text == new_text else ("insert" if not old_text else "delete")
        return [_BLK[tag](text=ln) for ln in (new_text or old_text).split("\n")]
    if "\n" not in old_text and "\n" not in new_text:
        return _diff_line_pair(old_text, new_text, locale)
    old_l, new_l, out = old_text.split("\n"), new_text.split("\n"), list[DiffBlock]()
    sm = difflib.SequenceMatcher(None, old_l, new_l, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if cls := _BLK.get(tag):
            out.extend(cls(text=ln) for ln in (old_l[i1:i2] if tag == "delete" else new_l[j1:j2]))
        elif i2 - i1 == j2 - j1:
            for ol, nl in zip(old_l[i1:i2], new_l[j1:j2], strict=True):
                out.extend(_diff_line_pair(ol, nl, locale))
        else:
            out.extend(_align_unequal(old_l[i1:i2], new_l[j1:j2], locale))
    return out
