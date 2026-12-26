from __future__ import annotations

import hashlib
import itertools
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Generator, Iterable, Sequence
from collections.abc import Set as AbstractSet
from typing import cast

import msgspec

from homodgcat.core import codec
from homodgcat.core.diff import DiffBlock
from homodgcat.core.types import ExcelChangeKind, is_ascii_int

EXPLICIT_HASH_SUFFIXES: tuple[str, ...] = (
    *(f"TextMapHash{s}" for s in ("", "s", "es", "List", "Vec")),
    *(f"_text_map_hash{s}" for s in ("", "es", "_list")),
)
_JSON_DECODER = json.JSONDecoder()
_SIMPLE_ASCII_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")
_TOP_LEVEL_LINE_RE = re.compile(rb"(?<=\n)  [^ \n][^\n]*")
_BYTES_TOKS = (b"  {", b"  [", b'  "', b": {", (b"  }", b"  },"), (b"  ]", b"  ],"))
_STR_TOKS = ("  {", "  [", '  "', ": {", ("  }", "  },"), ("  ]", "  ],"))


class _SecondaryTextFieldBase(
    msgspec.Struct, frozen=True, kw_only=True, gc=False, tag_field="kind"
):
    text: str


class UnchangedExcelFieldSecondary(
    _SecondaryTextFieldBase, frozen=True, kw_only=True, tag="unchanged"
):
    pass


class AddedExcelFieldSecondary(_SecondaryTextFieldBase, frozen=True, kw_only=True, tag="added"):
    pass


class RemovedExcelFieldSecondary(_SecondaryTextFieldBase, frozen=True, kw_only=True, tag="removed"):
    pass


class ModifiedExcelFieldSecondary(
    msgspec.Struct, frozen=True, kw_only=True, gc=False, tag="modified", tag_field="kind"
):
    diff: list[DiffBlock]


ExcelDiffFieldSecondary = (
    UnchangedExcelFieldSecondary
    | AddedExcelFieldSecondary
    | RemovedExcelFieldSecondary
    | ModifiedExcelFieldSecondary
)


class _ExcelFieldBase(msgspec.Struct, frozen=True, kw_only=True, gc=False, tag_field="kind"):
    field: str
    text_key: str
    text: str


class UnchangedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, tag="unchanged"):
    new_line: int | None = None
    secondary: ExcelDiffFieldSecondary | None = None


class AddedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, tag="added"):
    new_line: int | None = None
    secondary: ExcelDiffFieldSecondary | None = None


class RemovedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, tag="removed"):
    secondary: ExcelDiffFieldSecondary | None = None


class ModifiedExcelField(
    msgspec.Struct, frozen=True, kw_only=True, gc=False, tag="modified", tag_field="kind"
):
    field: str
    old_text_key: str
    new_text_key: str
    diff: list[DiffBlock]
    new_line: int | None = None
    secondary: ExcelDiffFieldSecondary | None = None


ExcelDiffField = UnchangedExcelField | AddedExcelField | RemovedExcelField | ModifiedExcelField


class ExcelDiffRecord(msgspec.Struct, frozen=True, kw_only=True):
    change_kind: ExcelChangeKind
    record_id: str | None = None
    new_line: int | None = None
    fields: list[ExcelDiffField] = msgspec.field(default_factory=list)


class ExcelFieldDiffSummary(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    field: str
    added: int = 0
    modified: int = 0
    removed: int = 0


class ExcelDiffBlob(msgspec.Struct, frozen=True, kw_only=True):
    id_field: str | None = None
    field_summaries: list[ExcelFieldDiffSummary] = msgspec.field(default_factory=list)
    records: list[ExcelDiffRecord] = msgspec.field(default_factory=list)


compress_excel_bytes = codec.zstd_compress
decompress_excel_bytes = codec.zstd_decompress
encode_excel_diff_blob = codec.encode_zstd_msgpack


def is_explicit_hash_field(field_name: str) -> bool:
    return field_name.endswith(EXPLICIT_HASH_SUFFIXES)


def format_canonical_excel_json(payload: object) -> bytes:
    return msgspec.json.format(codec.JSON_ENCODER.encode(payload), indent=2)


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode_line_hashes(line_hashes: Sequence[tuple[int, str]]) -> bytes:
    if not line_hashes:
        return b""
    deltas = [b - a for a, b in itertools.pairwise((0, *(ln for ln, _ in line_hashes)))]
    hashes = [int(k) if is_ascii_int(k, allow_negative=True) else k for _, k in line_hashes]
    return codec.encode_zstd_msgpack((deltas, hashes))


def decode_line_hashes(raw: bytes) -> list[tuple[int, str]]:
    if not raw:
        return []
    deltas, hashes = codec.decode_zstd_msgpack(raw, tuple[list[int], list[int | str]])
    return [(ln, str(k)) for ln, k in zip(itertools.accumulate(deltas), hashes, strict=True)]


def decode_excel_diff_blob(raw: bytes) -> ExcelDiffBlob:
    return codec.decode_zstd_msgpack(raw, ExcelDiffBlob) if raw else ExcelDiffBlob()


def _walk_json_lines(
    lines: Sequence[str], *, start_line: int = 1, dod: bool = False, keyed: bool = False
) -> Generator[tuple[int, list[str], list[str], str | None, str, int | None]]:
    stack, path, slots = list[tuple[int, int, int]](), list[str](), list[str]()
    for ln, raw in enumerate(lines, start_line):
        if not (s := raw.strip()):
            continue
        if not stack:
            if s in ("[", "{") or (keyed and s.endswith(": {")):
                stack.append((0 if s == "[" else -1, 0, 0))
            continue
        if s in ("}", "},", "]", "],"):
            _, pd, sd = stack.pop()
            del path[pd:], slots[sd:]
            continue
        state, pd, sd = stack[-1]
        if state < 0:
            sep = s.find('": ', 1) if s[0] == '"' else -1
            if sep != -1 and "\\" not in (k := s[1:sep]) and '"' not in k:
                key, val = k, s[sep + 3 :]
            else:
                try:
                    rk, end = _JSON_DECODER.raw_decode(s)
                except ValueError:
                    continue
                if not isinstance(rk, str) or s[end : end + 2] != ": ":
                    continue
                key, val = rk, s[end + 2 :]
            idx = None
        else:
            stack[-1] = (state + 1, pd, sd)
            key, val, idx = None, s, state
        if val in ("{", "["):
            stack.append((0 if val == "[" else -1, len(path), len(slots)))
            if key is None:
                slots.append(f"[{idx}]")
            elif not (val == "{" and dod and len(stack) == 2):
                path.append(key)
                slots.append(key)
        else:
            yield ln, path, slots, key, val, idx


def _slot_path(slots: Sequence[str], key: str | None, idx: int | None) -> str:
    leaf = key if key is not None else f"[{idx}]"
    return "".join(p if i == 0 or p[0] == "[" else f".{p}" for i, p in enumerate((*slots, leaf)))


def collect_line_hashes(
    lines: Sequence[str],
    *,
    accepted_paths: AbstractSet[tuple[str, ...]],
    valid_hashes: AbstractSet[int],
    is_dict_of_dicts: bool = False,
    explicit_field_check: Callable[[str], bool] = is_explicit_hash_field,
) -> list[tuple[int, str]]:
    if not valid_hashes:
        return []
    cache, out = dict[str, bool](), list[tuple[int, str]]()
    for ln, path, _, key, rv, _ in _walk_json_lines(lines, dod=is_dict_of_dicts):
        if not rv or rv[0] not in "-0123456789":
            continue
        if (ck := key if key is not None else (path[-1] if path else None)) is None:
            continue
        if (exp := cache.get(ck)) is None:
            exp = cache[ck] = explicit_field_check(ck)
        if not exp and ((*path, key) if key is not None else tuple(path)) not in accepted_paths:
            continue
        tok = rv.removesuffix(",")
        if is_ascii_int(tok, allow_negative=True) and (iv := int(tok)) and iv in valid_hashes:
            out.append((ln, str(iv)))
    return out


def _collect_depth1_line_hashes_bytes(
    canonical: bytes,
    accepted_paths: AbstractSet[tuple[str, ...]],
    valid_hashes: AbstractSet[int],
    payload: object,
    is_dict_of_dicts: bool,
) -> list[tuple[int, str]] | None:
    if not all(len(p) == 1 and _SIMPLE_ASCII_KEY_RE.match(p[0]) for p in accepted_paths):
        return None
    if not is_dict_of_dicts and not (
        isinstance(payload, list) and all(type(item) is dict for item in payload)
    ):
        return None
    find, count_nl, clen = canonical.find, canonical.count, len(canonical)
    results: list[tuple[int, str]] = []
    append, last_pos, cur_line = results.append, 0, 1
    keys_alt = (
        next(iter(accepted_paths))[0].encode("ascii")
        if len(accepted_paths) == 1
        else b"(?:" + b"|".join(sorted(p[0].encode("ascii") for p in accepted_paths)) + b")"
    )
    pat = re.compile(b'\n    "' + keys_alt + b'": (-?[1-9][0-9]*|\\[)(?=,|\n)')
    for match in pat.finditer(canonical):
        pos = match.start()
        cur_line += count_nl(b"\n", last_pos, pos) + 1
        last_pos = pos + 1
        val_b = match.group(1)
        if val_b != b"[":
            if int(val_b) in valid_hashes:
                append((cur_line, val_b.decode("ascii")))
            continue
        sub_line, scan_pos = cur_line, match.end() + 1
        while scan_pos < clen:
            send = clen if (snl := find(b"\n", scan_pos)) == -1 else snl
            sline = canonical[scan_pos:send]
            sub_line += 1
            if sline in (b"    ]", b"    ],"):
                break
            if not sline.startswith(b"      ") or len(sline) == 6 or sline[6] in (91, 123):
                return None
            tok = sline[6:].removesuffix(b",")
            if (
                tok
                and (tok[1:] if tok[0] == 45 else tok).isdigit()
                and (iv := int(tok)) in valid_hashes
                and iv
            ):
                append((sub_line, str(iv)))
            scan_pos = send + 1
    return results


def collect_line_hashes_from_canonical_bytes(
    canonical: bytes,
    *,
    accepted_paths: AbstractSet[tuple[str, ...]],
    valid_hashes: AbstractSet[int],
    payload: object,
    is_dict_of_dicts: bool = False,
    explicit_paths_included: bool = False,
) -> tuple[list[tuple[int, str]], int]:
    if not canonical:
        return [], 0
    ap, vh, dod = accepted_paths, valid_hashes, is_dict_of_dicts
    can_fast = bool(ap and vh and (explicit_paths_included or b"Hash" not in canonical))
    fast = _collect_depth1_line_hashes_bytes(canonical, ap, vh, payload, dod) if can_fast else None
    if fast is not None:
        return fast, canonical.count(b"\n") + (not canonical.endswith(b"\n"))
    lines = canonical.decode("utf-8").splitlines()
    res = collect_line_hashes(lines, accepted_paths=ap, valid_hashes=vh, is_dict_of_dicts=dod)
    return res, len(lines)


def _scan_spans[S: (str, bytes)](
    items: Iterable[tuple[S, int, int]],
    is_list: bool,
    toks: tuple[S, S, S, S, tuple[S, S], tuple[S, S]],
    fallback_end: int,
) -> list[tuple[int, int]]:
    oo, oa, q, co, clo, cla = toks
    it, spans = iter(items), list[tuple[int, int]]()
    for ln, s, e in it:
        is_obj = ln == oo if is_list else ln[:3] == q and ln[-3:] == co
        if cl := clo if is_obj else (cla if is_list and ln == oa else None):
            spans.append((s, next((ce for cln, _, ce in it if cln in cl), fallback_end)))
        elif is_list or ln[:3] == q:
            spans.append((s, e))
    return spans


def find_top_level_record_byte_spans(
    raw: bytes, *, is_dict_of_dicts: bool = False
) -> list[tuple[int, int]]:
    first = raw if (nl0 := raw.find(b"\n")) == -1 else raw[:nl0]
    if not raw or first not in (b"[", b"{"):
        return []
    if first == b"{" and not is_dict_of_dicts:
        return [(0, len(raw))]
    trimmed = len(raw) - raw.endswith(b"\n")
    if (last_nl := raw.rfind(b"\n", 0, trimmed)) <= nl0:
        return []
    it = ((m.group(0), m.start(), m.end()) for m in _TOP_LEVEL_LINE_RE.finditer(raw, nl0, last_nl))
    return _scan_spans(it, first == b"[", _BYTES_TOKS, trimmed)


def find_top_level_record_spans(
    lines: Sequence[str], *, is_dict_of_dicts: bool = False
) -> list[tuple[int, int]]:
    if not lines or lines[0] not in ("[", "{"):
        return []
    if lines[0] == "{" and not is_dict_of_dicts:
        return [(1, len(lines))]
    end = len(lines) - 1
    it = ((lines[i], i + 1, i + 1) for i in range(1, end))
    return _scan_spans(it, lines[0] == "[", _STR_TOKS, end + 1)


def index_record_field_lines(
    record_lines: Sequence[str], *, start_line: int, target_paths: AbstractSet[tuple[str, ...]]
) -> dict[str, int]:
    out: dict[str, int] = {}
    if target_paths:
        for ln, p, sl, k, _, i in _walk_json_lines(record_lines, start_line=start_line, keyed=True):
            if ((*p, k) if k is not None else tuple(p)) in target_paths:
                out.setdefault(_slot_path(sl, k, i), ln)
    return out


def index_record_line_paths(
    record_lines: Sequence[str], *, start_line: int, target_lines: AbstractSet[int]
) -> dict[int, str]:
    if not target_lines:
        return {}
    it = _walk_json_lines(record_lines, start_line=start_line, keyed=True)
    return {ln: _slot_path(sl, k, i) for ln, _, sl, k, _, i in it if ln in target_lines}


def summarize_line_hashes(line_hashes: Sequence[tuple[int, str]]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for ln, k in line_hashes:
        out[k] = (out[k][0], out[k][1] + 1) if k in out else (ln, 1)
    return out


def is_canonical_dict_of_dicts(lines: Sequence[str]) -> bool:
    if len(lines) < 3 or lines[0] != "{":
        return False
    top = [ln for ln in lines[1:-1] if ln.startswith('  "')]
    return bool(top) and all(ln.endswith((": {", ": {}", ": {},")) for ln in top)


def _scalar_anchor(v: object) -> str | None:
    return str(v) if type(v) is int else (v if isinstance(v, str) and v else None)


def _anchor_priority(name: str) -> tuple[int, str]:
    lo = name.lower()
    return (0 if lo == "id" else 1 if lo.endswith("id") else 3 if lo.endswith("hash") else 2, name)


def _unique_ids(
    rows: Sequence[dict[str, object]], cols: tuple[str, ...]
) -> list[str | None] | None:
    n, need, single = len(rows), 0.95 * len(rows), len(cols) == 1
    seen, vals = set[str | tuple[str, ...]](), list[str | None]([None] * n)
    mi, mn, pos, one, abs_ = -1, 0, single, False, single
    for i, row in enumerate(rows):
        parts = [a for c in cols if (a := _scalar_anchor(row.get(c))) is not None]
        if len(parts) < len(cols):
            abs_, mn, mi = abs_ and cols[0] not in row, mn + 1, i
            if (not single or mn > 1) and n - mn < need:
                return None
            continue
        if single:
            raw = row[cols[0]]
            pos, one = pos and type(raw) is int and raw > 0, one or raw == 1
        key: str | tuple[str, ...] = parts[0] if single else tuple(parts)
        if key in seen:
            return None
        seen.add(key)
        vals[i] = parts[0] if single else ", ".join(parts)
    if mn == 1 and abs_ and pos and one and len(seen) >= 2:
        vals[mi] = "0"
        seen.add("0")
    return vals if len(seen) >= need else None


def resolve_record_ids(
    payload: object, *, hash_roots: AbstractSet[str] = frozenset()
) -> tuple[str | None, list[str | None], list[int]]:
    if isinstance(payload, dict):
        if payload and all(isinstance(v, dict) for v in payload.values()):
            vs = cast("Sequence[dict[str, object]]", list(payload.values()))
            return None, [str(k) for k in payload], [len(v) for v in vs]
        return None, [None], [len(payload)]
    if not isinstance(payload, list):
        return None, [], []
    counts = [len(x) if isinstance(x, dict) else 0 for x in payload]
    didx = [i for i, x in enumerate(payload) if isinstance(x, dict)]
    if not (rows := [cast("dict[str, object]", payload[i]) for i in didx]):
        return None, [None] * len(payload), counts
    sample = rows if len(rows) <= 512 else (*rows[:256], *rows[-256:])
    cands = sorted(
        {k for r in sample for k in r if k not in hash_roots and not is_explicit_hash_field(k)},
        key=_anchor_priority,
    )

    def _pick(seq: Iterable[tuple[str, ...]]) -> tuple[str, list[str | None]] | None:
        return next(((", ".join(cs), ids) for cs in seq if (ids := _unique_ids(rows, cs))), None)

    found = _pick((k,) for k in cands)
    if found is None and 2 <= len(rows) <= 5_000:
        ranked = sorted(
            (-len(u), _anchor_priority(k), k)
            for k in cands
            if len(sc := [a for r in rows if (a := _scalar_anchor(r.get(k))) is not None])
            >= 0.95 * len(rows)
            and len(u := set(sc)) > 1
        )
        pool = [k for _, _, k in ranked[:10]]
        found = _pick((*itertools.combinations(pool, 2), *itertools.combinations(pool[:6], 3)))
    if found is None:
        return None, [None] * len(payload), counts
    if len(rows) == len(payload):
        return found[0], found[1], counts
    out: list[str | None] = [None] * len(payload)
    for pos, i in enumerate(didx):
        out[i] = found[1][pos]
    return found[0], out, counts


def extract_hash_root_fields(
    lines: Sequence[str], line_hashes: Sequence[tuple[int, str]]
) -> set[str]:
    roots: set[str] = set()
    for line_no, _ in line_hashes:
        for idx in range(line_no - 1, -1, -1) if 0 < line_no <= len(lines) else ():
            if (ln := lines[idx]).startswith('    "'):
                if (end := ln.find('": ', 5)) != -1:
                    roots.add(ln[5:end])
                break
            if ln.startswith("  ") and not ln.startswith("    "):
                break
    return roots


def align_line_window_to_records(
    spans: Sequence[tuple[int, int]], start_line: int, end_line: int, *, total_lines: int
) -> tuple[int, int]:
    if not spans or start_line > end_line:
        return start_line, end_line
    first = bisect_left(spans, start_line, key=lambda s: s[1])
    last = bisect_right(spans, end_line, key=lambda s: s[0]) - 1
    if first >= len(spans) or last < 0 or first > last:
        return start_line, end_line
    a_s, a_e = min(start_line, spans[first][0]), max(end_line, spans[last][1])
    return (1 if a_s <= 2 else a_s), (total_lines if a_e >= total_lines - 1 else a_e)


def search_raw_excel_records(
    raw: bytes,
    query: str,
    *,
    is_dict_of_dicts: bool = False,
    max_matches: int = 1_000,
    max_snippets_per_record: int = 2,
) -> tuple[list[tuple[int, int, list[tuple[int, str]]]], bool]:
    needle, hay = query.encode("utf-8").lower(), raw.lower()
    if not needle or (hit := hay.find(needle)) == -1:
        return [], False
    if not (spans := find_top_level_record_byte_spans(raw, is_dict_of_dicts=is_dict_of_dicts)):
        return [], False
    starts, matches = [s for s, _ in spans], list[tuple[int, int, list[tuple[int, str]]]]()
    while hit != -1:
        if (idx := bisect_right(starts, hit) - 1) < 0 or hit > spans[idx][1]:
            hit = hay.find(needle, hit + len(needle))
            continue
        rs, re_ = spans[idx]
        if len(matches) >= max_matches:
            return matches, True
        snips, sp = list[tuple[int, str]](), hit
        while sp != -1 and sp < re_ and len(snips) < max_snippets_per_record:
            ls = rs if (nl := raw.rfind(b"\n", rs, sp)) == -1 else nl + 1
            le = re_ if (nl := raw.find(b"\n", sp, re_)) == -1 else nl
            snips.append((ls, raw[ls:le].decode("utf-8", errors="replace")))
            sp = hay.find(needle, le + 1, re_) if le + 1 < re_ else -1
        matches.append((rs, re_, snips))
        hit = hay.find(needle, max(re_, hit) + 1)
    return matches, False
