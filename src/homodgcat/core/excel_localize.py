from __future__ import annotations

import hashlib
import itertools
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Generator, Sequence
from collections.abc import Set as AbstractSet
from typing import cast

import msgspec

from homodgcat.core import codec
from homodgcat.core.diff import DiffBlock
from homodgcat.core.types import ExcelChangeKind, is_ascii_int

EXPLICIT_HASH_SUFFIXES: tuple[str, ...] = (
    "TextMapHash",
    "TextMapHashs",
    "TextMapHashes",
    "TextMapHashList",
    "TextMapHashVec",
    "_text_map_hash",
    "_text_map_hashes",
    "_text_map_hash_list",
)
_JSON_ENCODER = msgspec.json.Encoder()
_JSON_DECODER = json.JSONDecoder()
_SIMPLE_ASCII_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")
_TOP_LEVEL_LINE_RE = re.compile(rb"(?<=\n)  [^ \n][^\n]*")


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


def is_explicit_hash_field(field_name: str) -> bool:
    return field_name.endswith(EXPLICIT_HASH_SUFFIXES)


def format_canonical_excel_json(payload: object) -> bytes:
    return msgspec.json.format(_JSON_ENCODER.encode(payload), indent=2)


compress_excel_bytes = codec.zstd_compress
decompress_excel_bytes = codec.zstd_decompress
encode_excel_diff_blob = codec.encode_zstd_msgpack


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode_line_hashes(line_hashes: Sequence[tuple[int, str]]) -> bytes:
    if not line_hashes:
        return b""
    deltas: list[int] = []
    hashes: list[int | str] = []
    prev = 0
    for line_no, key in line_hashes:
        deltas.append(line_no - prev)
        prev = line_no
        hashes.append(int(key) if is_ascii_int(key, allow_negative=True) else key)
    return codec.encode_zstd_msgpack((deltas, hashes))


def decode_line_hashes(raw: bytes) -> list[tuple[int, str]]:
    if not raw:
        return []
    deltas, hashes = codec.decode_zstd_msgpack(raw, tuple[list[int], list[int | str]])
    return [(ln, str(k)) for ln, k in zip(itertools.accumulate(deltas), hashes, strict=True)]


def decode_excel_diff_blob(raw: bytes) -> ExcelDiffBlob:
    return codec.decode_zstd_msgpack(raw, ExcelDiffBlob) if raw else ExcelDiffBlob()


def _walk_json_lines(
    lines: Sequence[str],
    *,
    start_line: int = 1,
    is_dict_of_dicts: bool = False,
    allow_keyed_root: bool = False,
) -> Generator[tuple[int, list[str], list[str], str | None, str, int | None]]:
    stack: list[tuple[bool, bool, bool]] = []
    counts: list[int] = []
    path: list[str] = []
    slots: list[str] = []
    for offset, raw in enumerate(lines):
        if not (s := raw.strip()):
            continue
        if not stack:
            if s in ("[", "{") or (allow_keyed_root and s.endswith(": {")):
                stack.append((s != "[", False, False))
                counts.append(0)
            continue
        if s in ("}", "},", "]", "],"):
            _, has_path, has_slot = stack.pop()
            counts.pop()
            if has_path:
                path.pop()
            if has_slot:
                slots.pop()
            continue
        if stack[-1][0]:
            if not s.startswith('"'):
                continue
            if (sep := s.find('": ', 1)) != -1 and "\\" not in s[1:sep] and '"' not in s[1:sep]:
                key, val = s[1:sep], s[sep + 3 :]
            else:
                try:
                    key, end = _JSON_DECODER.raw_decode(s)
                except ValueError:
                    continue
                if not isinstance(key, str) or s[end : end + 2] != ": ":
                    continue
                val = s[end + 2 :]
            if val in ("{", "["):
                push = not (val == "{" and is_dict_of_dicts and len(stack) == 1)
                stack.append((val == "{", push, push))
                counts.append(0)
                if push:
                    path.append(key)
                    slots.append(key)
            else:
                yield start_line + offset, path, slots, key, val, None
        else:
            idx = counts[-1]
            counts[-1] = idx + 1
            if s in ("{", "["):
                stack.append((s == "{", False, True))
                counts.append(0)
                slots.append(f"[{idx}]")
            else:
                yield start_line + offset, path, slots, None, s, idx


def collect_line_hashes(
    lines: Sequence[str],
    *,
    accepted_paths: AbstractSet[tuple[str, ...]],
    valid_hashes: AbstractSet[int],
    is_dict_of_dicts: bool = False,
    explicit_field_check: Callable[[str], bool] = is_explicit_hash_field,
) -> list[tuple[int, str]]:
    if not lines or not valid_hashes:
        return []
    leaf_keys = frozenset(p[-1] for p in accepted_paths if p)
    explicit_cache: dict[str, bool] = {}
    results: list[tuple[int, str]] = []
    for line_no, path, _, key, raw_val, _ in _walk_json_lines(
        lines, is_dict_of_dicts=is_dict_of_dicts
    ):
        if not raw_val or raw_val[0] not in "-0123456789":
            continue
        check_key = key if key is not None else (path[-1] if path else None)
        if check_key is None:
            continue
        if (is_exp := explicit_cache.get(check_key)) is None:
            is_exp = explicit_cache[check_key] = explicit_field_check(check_key)
        if not is_exp and not (
            (key in leaf_keys and (*path, key) in accepted_paths)
            if key is not None
            else tuple(path) in accepted_paths
        ):
            continue
        tok = raw_val.removesuffix(",")
        if is_ascii_int(tok, allow_negative=True) and (iv := int(tok)) and iv in valid_hashes:
            results.append((line_no, str(iv)))
    return results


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
    if accepted_paths and valid_hashes and (explicit_paths_included or b"Hash" not in canonical):
        fast = _collect_depth1_line_hashes_bytes(
            canonical, accepted_paths, valid_hashes, payload, is_dict_of_dicts
        )
        if fast is not None:
            return fast, canonical.count(b"\n") + (not canonical.endswith(b"\n"))
    lines = canonical.decode("utf-8").splitlines()
    hashes = collect_line_hashes(
        lines,
        accepted_paths=accepted_paths,
        valid_hashes=valid_hashes,
        is_dict_of_dicts=is_dict_of_dicts,
    )
    return hashes, len(lines)


def _block_close_byte(line: bytes, *, is_list: bool) -> bytes | None:
    if line == b"  {" if is_list else line.startswith(b'  "') and line.endswith(b": {"):
        return b"}"
    return b"]" if is_list and line == b"  [" else None


def find_top_level_record_byte_spans(
    raw: bytes, *, is_dict_of_dicts: bool = False
) -> list[tuple[int, int]]:
    if not raw:
        return []
    nl0 = raw.find(b"\n")
    first = raw if nl0 == -1 else raw[:nl0]
    if first not in (b"[", b"{"):
        return []
    if first == b"{" and not is_dict_of_dicts:
        return [(0, len(raw))]
    trimmed_end = len(raw) - raw.endswith(b"\n")
    if (last_nl := raw.rfind(b"\n", 0, trimmed_end)) <= nl0:
        return []
    is_list = first == b"["
    matches = list(_TOP_LEVEL_LINE_RE.finditer(raw, nl0, last_nl))
    total, idx = len(matches), 0
    spans: list[tuple[int, int]] = []
    while idx < total:
        match = matches[idx]
        line = match.group(0)
        if (close_ch := _block_close_byte(line, is_list=is_list)) is not None:
            closing = (b"  " + close_ch, b"  " + close_ch + b",")
            close_idx = idx + 1
            while close_idx < total and matches[close_idx].group(0) not in closing:
                close_idx += 1
            if close_idx < total:
                spans.append((match.start(), matches[close_idx].end()))
                idx = close_idx + 1
            else:
                spans.append((match.start(), trimmed_end))
                break
        else:
            if is_list or line.startswith(b'  "'):
                spans.append((match.start(), match.end()))
            idx += 1
    return spans


def find_top_level_record_spans(
    lines: Sequence[str], *, is_dict_of_dicts: bool = False
) -> list[tuple[int, int]]:
    if not lines or lines[0] not in ("[", "{"):
        return []
    if lines[0] == "{" and not is_dict_of_dicts:
        return [(1, len(lines))]
    spans: list[tuple[int, int]] = []
    idx, end, is_list = 1, len(lines) - 1, lines[0] == "["
    while idx < end:
        line = lines[idx]
        closing = (
            ("  }", "  },")
            if (line == "  {" if is_list else line.startswith('  "') and line.endswith(": {"))
            else ("  ]", "  ],")
            if is_list and line == "  ["
            else None
        )
        if closing:
            close_idx = next((p for p in range(idx + 1, end) if lines[p] in closing), end)
            spans.append((idx + 1, close_idx + 1))
            idx = close_idx + 1
        else:
            if is_list or line.startswith('  "'):
                spans.append((idx + 1, idx + 1))
            idx += 1
    return spans


def _format_slot_path(slots: Sequence[str], key: str | None, idx: int | None) -> str | None:
    parts = (*slots, key) if key is not None else (*slots, f"[{idx}]") if idx is not None else ()
    if not parts:
        return None
    return "".join(p if (i == 0 or p.startswith("[")) else f".{p}" for i, p in enumerate(parts))


def index_record_field_lines(
    record_lines: Sequence[str], *, start_line: int, target_paths: AbstractSet[tuple[str, ...]]
) -> dict[str, int]:
    if not record_lines or not target_paths:
        return {}
    leaf_keys = frozenset(p[-1] for p in target_paths if p)
    field_lines: dict[str, int] = {}
    for line_no, path, slots, key, _, idx in _walk_json_lines(
        record_lines, start_line=start_line, allow_keyed_root=True
    ):
        matched = (
            (key in leaf_keys and (*path, key) in target_paths)
            if key is not None
            else (idx is not None and tuple(path) in target_paths)
        )
        if matched and (formatted := _format_slot_path(slots, key, idx)):
            field_lines.setdefault(formatted, line_no)
    return field_lines


def summarize_line_hashes(line_hashes: Sequence[tuple[int, str]]) -> dict[str, tuple[int, int]]:
    summary: dict[str, tuple[int, int]] = {}
    for line_no, text_key in line_hashes:
        prev = summary.get(text_key)
        summary[text_key] = (prev[0], prev[1] + 1) if prev is not None else (line_no, 1)
    return summary


def is_canonical_dict_of_dicts(lines: Sequence[str]) -> bool:
    if len(lines) < 3 or lines[0] != "{":
        return False
    top_props = [line for line in lines[1:-1] if line.startswith('  "')]
    return bool(top_props) and all(line.endswith((": {", ": {}", ": {},")) for line in top_props)


def index_record_line_paths(
    record_lines: Sequence[str], *, start_line: int, target_lines: AbstractSet[int]
) -> dict[int, str]:
    if not record_lines or not target_lines:
        return {}
    return {
        line_no: formatted
        for line_no, _, slots, key, _, idx in _walk_json_lines(
            record_lines, start_line=start_line, allow_keyed_root=True
        )
        if line_no in target_lines and (formatted := _format_slot_path(slots, key, idx))
    }


def _scalar_anchor(value: object) -> str | None:
    return (
        str(value) if type(value) is int else (value if isinstance(value, str) and value else None)
    )


def _anchor_priority(field_name: str, hash_roots: AbstractSet[str]) -> tuple[int, int, str]:
    lower = field_name.lower()
    tier = (
        0
        if lower == "id"
        else 1
        if lower.endswith(("id", "_id"))
        else 3
        if lower.endswith("hash")
        else 2
    )
    return (int(field_name in hash_roots or is_explicit_hash_field(field_name)), tier, field_name)


def _unique_ids(
    rows: Sequence[dict[str, object]], columns: tuple[str, ...]
) -> list[str | None] | None:
    total, needed, single = len(rows), 0.95 * len(rows), len(columns) == 1
    seen: set[str | tuple[str, ...]] = set()
    values: list[str | None] = [None] * total
    missing_idx, missing_count = -1, 0
    all_pos_int, has_one, missing_absent = single, False, single
    for idx, row in enumerate(rows):
        if single:
            absent = columns[0] not in row
            raw = None if absent else row[columns[0]]
            key: str | tuple[str, ...] | None = None if absent else _scalar_anchor(raw)
            label = key or ""
        else:
            absent, raw = False, None
            parts = [a for c in columns if (a := _scalar_anchor(row.get(c))) is not None]
            key, label = (
                (tuple(parts), ", ".join(parts)) if len(parts) == len(columns) else (None, "")
            )
        if key is None:
            missing_absent = missing_absent and absent
            missing_count += 1
            missing_idx = idx
            if (not single or missing_count > 1) and total - missing_count < needed:
                return None
            continue
        if single:
            if type(raw) is not int or raw <= 0:
                all_pos_int = False
            elif raw == 1:
                has_one = True
        if key in seen:
            return None
        seen.add(key)
        values[idx] = label
    if missing_count == 1 and missing_absent and all_pos_int and has_one and len(seen) >= 2:
        values[missing_idx] = "0"
        seen.add("0")
    return values if len(seen) >= needed else None


def resolve_record_ids(
    payload: object, *, hash_roots: AbstractSet[str] = frozenset()
) -> tuple[str | None, list[str | None], list[int]]:
    if isinstance(payload, dict):
        if payload and all(isinstance(v, dict) for v in payload.values()):
            return (
                None,
                [str(k) for k in payload],
                [len(cast("dict[str, object]", v)) for v in payload.values()],
            )
        return None, [None], [len(payload)]
    if not isinstance(payload, list):
        return None, [], []
    total_items = len(payload)
    field_counts = [len(item) if isinstance(item, dict) else 0 for item in payload]
    dict_indices = [idx for idx, item in enumerate(payload) if isinstance(item, dict)]
    rows = [cast("dict[str, object]", payload[idx]) for idx in dict_indices]
    if not rows:
        return None, [None] * total_items, field_counts

    def _scatter(ids: list[str | None]) -> list[str | None]:
        out: list[str | None] = [None] * total_items
        for pos, item_idx in enumerate(dict_indices):
            out[item_idx] = ids[pos]
        return out

    sample = rows if len(rows) <= 512 else (*rows[:256], *rows[-256:])
    ordered_keys = sorted(
        {k for row in sample for k in row}, key=lambda name: _anchor_priority(name, hash_roots)
    )
    non_unique: list[str] = []
    for key in ordered_keys:
        if key in hash_roots or is_explicit_hash_field(key):
            continue
        if (unique_ids := _unique_ids(rows, (key,))) is not None:
            return key, _scatter(unique_ids), field_counts
        non_unique.append(key)
    if 2 <= len(rows) <= 5_000:
        min_cov = 0.95 * len(rows)
        ranked = [
            (len(uniq), key)
            for key in non_unique
            if len(sc := [a for r in rows if (a := _scalar_anchor(r.get(key))) is not None])
            >= min_cov
            and len(uniq := set(sc)) > 1
        ]
        ranked.sort(key=lambda item: (-item[0], _anchor_priority(item[1], hash_roots)))
        pool = [key for _, key in ranked[:10]]
        for arity, cols_pool in ((2, pool), (3, pool[:6])):
            for cols in itertools.combinations(cols_pool, arity):
                if (comp_ids := _unique_ids(rows, cols)) is not None:
                    return ", ".join(cols), _scatter(comp_ids), field_counts
    return None, [None] * total_items, field_counts


def extract_hash_root_fields(
    lines: Sequence[str], line_hashes: Sequence[tuple[int, str]]
) -> set[str]:
    roots: set[str] = set()
    total_lines = len(lines)
    for line_no, _ in line_hashes if total_lines else ():
        idx = line_no - 1
        while 0 <= idx < total_lines:
            ln = lines[idx]
            if ln.startswith('    "'):
                if (end_quote := ln.find('": ', 5)) != -1:
                    roots.add(ln[5:end_quote])
                break
            if ln.startswith("  ") and not ln.startswith("    "):
                break
            idx -= 1
    return roots


def align_line_window_to_records(
    spans: Sequence[tuple[int, int]], start_line: int, end_line: int, *, total_lines: int
) -> tuple[int, int]:
    if not spans or start_line > end_line:
        return start_line, end_line
    first_idx = bisect_left([s[1] for s in spans], start_line)
    last_idx = bisect_right([s[0] for s in spans], end_line) - 1
    if first_idx >= len(spans) or last_idx < 0 or first_idx > last_idx:
        return start_line, end_line
    aligned_start = min(start_line, spans[first_idx][0])
    aligned_end = max(end_line, spans[last_idx][1])
    return (
        1 if aligned_start <= 2 else max(1, aligned_start),
        total_lines if aligned_end >= total_lines - 1 else min(total_lines, aligned_end),
    )


def _find_record_byte_bounds(
    raw: bytes, hit_pos: int, *, is_list: bool, is_dict_of_dicts: bool
) -> tuple[int, int] | None:
    if not is_list and not is_dict_of_dicts:
        return (0, len(raw))
    raw_len = len(raw)
    line_end_pos = raw.find(b"\n", hit_pos)
    search_end = min(raw_len, max(hit_pos + 3, raw_len if line_end_pos == -1 else line_end_pos))
    rec_start, first_end = -1, -1
    while search_end > 0:
        if (cand := raw.rfind(b"\n  ", 0, search_end)) == -1:
            return None
        line_start = cand + 1
        line_end = raw_len if (nl := raw.find(b"\n", line_start)) == -1 else nl
        if (
            line_start + 2 >= raw_len
            or raw[line_start + 2] == 32
            or raw[line_start:line_end] in (b"  }", b"  },", b"  ]", b"  ],")
        ):
            search_end = cand
            continue
        rec_start, first_end = line_start, line_end
        break
    if rec_start == -1:
        return None
    if (close_ch := _block_close_byte(raw[rec_start:first_end], is_list=is_list)) is None:
        return (rec_start, first_end)
    if (close_pos := raw.find(b"\n  " + close_ch, first_end)) == -1:
        return (rec_start, raw_len)
    return (rec_start, raw_len if (nl := raw.find(b"\n", close_pos + 1)) == -1 else nl)


def search_raw_excel_records(
    raw: bytes,
    query: str,
    *,
    is_dict_of_dicts: bool = False,
    max_matches: int = 1_000,
    max_snippets_per_record: int = 2,
) -> tuple[list[tuple[int, int, list[tuple[int, str]]]], bool]:
    needle = query.encode("utf-8").lower()
    if not raw or not needle:
        return [], False
    is_list, haystack, raw_len = raw.startswith(b"["), raw.lower(), len(raw)
    pos, seen_starts = 0, set[int]()
    matches: list[tuple[int, int, list[tuple[int, str]]]] = []
    while pos < raw_len and (hit_pos := haystack.find(needle, pos)) != -1:
        bounds = _find_record_byte_bounds(
            raw, hit_pos, is_list=is_list, is_dict_of_dicts=is_dict_of_dicts
        )
        if bounds is None:
            pos = hit_pos + len(needle)
            continue
        rec_start, rec_end = bounds
        if hit_pos < rec_start or hit_pos > rec_end or rec_start in seen_starts:
            pos = max(rec_end, hit_pos) + 1
            continue
        if len(matches) >= max_matches:
            return matches, True
        seen_starts.add(rec_start)
        snippets: list[tuple[int, str]] = []
        snip_pos = hit_pos
        while snip_pos != -1 and snip_pos < rec_end and len(snippets) < max_snippets_per_record:
            ln_start = rec_start if (nl := raw.rfind(b"\n", rec_start, snip_pos)) == -1 else nl + 1
            ln_end = rec_end if (nl := raw.find(b"\n", snip_pos, rec_end)) == -1 else nl
            snippets.append((ln_start, raw[ln_start:ln_end].decode("utf-8", errors="replace")))
            snip_pos = haystack.find(needle, ln_end + 1, rec_end) if ln_end + 1 < rec_end else -1
        matches.append((rec_start, rec_end, snippets))
        pos = max(rec_end, hit_pos) + 1
    return matches, False
