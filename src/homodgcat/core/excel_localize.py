from __future__ import annotations

import hashlib
import itertools
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Generator, Sequence
from collections.abc import Set as AbstractSet
from functools import partial
from typing import Literal, cast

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
    _SecondaryTextFieldBase, frozen=True, kw_only=True, gc=False, tag="unchanged"
):
    pass


class AddedExcelFieldSecondary(
    _SecondaryTextFieldBase, frozen=True, kw_only=True, gc=False, tag="added"
):
    pass


class RemovedExcelFieldSecondary(
    _SecondaryTextFieldBase, frozen=True, kw_only=True, gc=False, tag="removed"
):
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


class UnchangedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, gc=False, tag="unchanged"):
    new_line: int | None = None
    secondary: ExcelDiffFieldSecondary | None = None


class AddedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, gc=False, tag="added"):
    new_line: int | None = None
    secondary: ExcelDiffFieldSecondary | None = None


class RemovedExcelField(_ExcelFieldBase, frozen=True, kw_only=True, gc=False, tag="removed"):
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
    for line_no, text_key in line_hashes:
        deltas.append(line_no - prev)
        prev = line_no
        hashes.append(int(text_key) if is_ascii_int(text_key, allow_negative=True) else text_key)
    return codec.encode_zstd_msgpack((deltas, hashes))


def decode_line_hashes(raw: bytes) -> list[tuple[int, str]]:
    if not raw:
        return []
    deltas, hashes = codec.decode_zstd_msgpack(raw, tuple[list[int], list[int | str]])
    out: list[tuple[int, str]] = []
    line_no = 0
    for delta, key in zip(deltas, hashes, strict=True):
        line_no += delta
        out.append((line_no, str(key)))
    return out


def decode_excel_diff_blob(raw: bytes) -> ExcelDiffBlob:
    return codec.decode_zstd_msgpack(raw, ExcelDiffBlob) if raw else ExcelDiffBlob()


def _walk_json_lines(
    lines: Sequence[str],
    *,
    start_line: int = 1,
    is_dict_of_dicts: bool = False,
    allow_keyed_root: bool = False,
) -> Generator[tuple[int, list[str], list[str], str | None, str, int | None]]:
    stack: list[list[object]] = []
    path: list[str] = []
    slots: list[str] = []
    for offset, raw in enumerate(lines):
        if not (stripped := raw.strip()):
            continue
        if not stack:
            if stripped in ("[", "{") or (allow_keyed_root and stripped.endswith(": {")):
                stack.append(["list" if stripped == "[" else "dict", None, None, 0])
            continue
        if stripped in ("}", "},", "]", "],"):
            frame = stack.pop()
            if frame[1] is not None:
                path.pop()
            if frame[2] is not None:
                slots.pop()
            continue
        top = stack[-1]
        if top[0] == "dict":
            if not stripped.startswith('"'):
                continue
            if (
                (sep := stripped.find('": ', 1)) != -1
                and "\\" not in stripped[1:sep]
                and '"' not in stripped[1:sep]
            ):
                key, val = stripped[1:sep], stripped[sep + 3 :]
            else:
                try:
                    key, end = _JSON_DECODER.raw_decode(stripped)
                except ValueError:
                    continue
                if not isinstance(key, str) or stripped[end : end + 2] != ": ":
                    continue
                val = stripped[end + 2 :]
            if val in ("{", "["):
                kind: Literal["dict", "list"] = "dict" if val == "{" else "list"
                segment = None if (kind == "dict" and is_dict_of_dicts and len(stack) == 1) else key
                stack.append([kind, segment, segment, 0])
                if segment is not None:
                    path.append(segment)
                    slots.append(segment)
            else:
                yield start_line + offset, path, slots, key, val, None
        else:
            idx = top[3]
            assert isinstance(idx, int)
            top[3] = idx + 1
            if stripped in ("{", "["):
                index_segment = f"[{idx}]"
                stack.append(["dict" if stripped == "{" else "list", None, index_segment, 0])
                slots.append(index_segment)
            else:
                yield start_line + offset, path, slots, None, stripped, idx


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
    leaf_keys = frozenset(path_parts[-1] for path_parts in accepted_paths if path_parts)
    explicit_cache: dict[str, bool] = {}
    results: list[tuple[int, str]] = []
    append = results.append
    vh_contains = valid_hashes.__contains__
    stack: list[list[object]] = []
    path: list[str] = []
    for offset, raw in enumerate(lines):
        if not (stripped := raw.strip()):
            continue
        if not stack:
            if stripped in ("[", "{"):
                stack.append(["list" if stripped == "[" else "dict", None])
            continue
        if stripped in ("}", "},", "]", "],"):
            frame = stack.pop()
            if frame[1] is not None:
                path.pop()
            continue
        top = stack[-1]
        if top[0] == "dict":
            if not stripped.startswith('"'):
                continue
            if (
                (sep := stripped.find('": ', 1)) != -1
                and "\\" not in stripped[1:sep]
                and '"' not in stripped[1:sep]
            ):
                key, val = stripped[1:sep], stripped[sep + 3 :]
            else:
                try:
                    key, end = _JSON_DECODER.raw_decode(stripped)
                except ValueError:
                    continue
                if not isinstance(key, str) or stripped[end : end + 2] != ": ":
                    continue
                val = stripped[end + 2 :]
            if val in ("{", "["):
                kind: Literal["dict", "list"] = "dict" if val == "{" else "list"
                segment = None if (kind == "dict" and is_dict_of_dicts and len(stack) == 1) else key
                stack.append([kind, segment])
                if segment is not None:
                    path.append(segment)
                continue
            if not val or val[0] not in "-0123456789":
                continue
            if (is_explicit := explicit_cache.get(key)) is None:
                is_explicit = explicit_cache[key] = explicit_field_check(key)
            if not (is_explicit or (key in leaf_keys and (*path, key) in accepted_paths)):
                continue
            value_token = val[:-1] if val[-1] == "," else val
            if (
                is_ascii_int(value_token, allow_negative=True)
                and (int_value := int(value_token)) != 0
                and vh_contains(int_value)
            ):
                append((1 + offset, str(int_value)))
        elif stripped in ("{", "["):
            stack.append(["dict" if stripped == "{" else "list", None])
        else:
            if not path or stripped[0] not in "-0123456789":
                continue
            check_key = path[-1]
            if (is_explicit := explicit_cache.get(check_key)) is None:
                is_explicit = explicit_cache[check_key] = explicit_field_check(check_key)
            if not (is_explicit or tuple(path) in accepted_paths):
                continue
            value_token = stripped[:-1] if stripped[-1] == "," else stripped
            if (
                is_ascii_int(value_token, allow_negative=True)
                and (int_value := int(value_token)) != 0
                and vh_contains(int_value)
            ):
                append((1 + offset, str(int_value)))
    return results


def _collect_depth1_line_hashes_bytes(
    canonical: bytes,
    accepted_paths: AbstractSet[tuple[str, ...]],
    valid_hashes: AbstractSet[int],
    payload: object,
    is_dict_of_dicts: bool,
) -> list[tuple[int, str]] | None:
    if not all(
        len(p) == 1 and _SIMPLE_ASCII_KEY_RE.match(p[0]) is not None for p in accepted_paths
    ):
        return None
    if not is_dict_of_dicts and not (
        isinstance(payload, list) and all(type(item) is dict for item in payload)
    ):
        return None
    find = canonical.find
    clen = len(canonical)
    results: list[tuple[int, str]] = []
    append = results.append
    count_nl = canonical.count
    last_pos = 0
    cur_line = 1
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
            iv = int(val_b)
            if iv in valid_hashes:
                append((cur_line, val_b.decode("ascii")))
        else:
            sub_line = cur_line
            scan_pos = match.end() + 1
            while scan_pos < clen:
                snl = find(b"\n", scan_pos)
                send = clen if snl == -1 else snl
                sline = canonical[scan_pos:send]
                sub_line += 1
                if sline in (b"    ]", b"    ],"):
                    break
                if not sline.startswith(b"      "):
                    return None
                item_b = sline[6:]
                if not item_b:
                    return None
                ib0 = item_b[0]
                if ib0 in (91, 123):
                    return None
                if 48 <= ib0 <= 57 or ib0 == 45:
                    tok = item_b[:-1] if item_b[-1] == 44 else item_b
                    digits = tok[1:] if ib0 == 45 else tok
                    if digits and digits.isdigit():
                        iv = int(tok)
                        if iv != 0 and iv in valid_hashes:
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
        fast_hashes = _collect_depth1_line_hashes_bytes(
            canonical, accepted_paths, valid_hashes, payload, is_dict_of_dicts
        )
        if fast_hashes is not None:
            line_count = canonical.count(b"\n") + (0 if canonical.endswith(b"\n") else 1)
            return fast_hashes, line_count
    lines = canonical.decode("utf-8").splitlines()
    return (
        collect_line_hashes(
            lines,
            accepted_paths=accepted_paths,
            valid_hashes=valid_hashes,
            is_dict_of_dicts=is_dict_of_dicts,
        ),
        len(lines),
    )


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
    trimmed_end = len(raw) - 1 if raw.endswith(b"\n") else len(raw)
    last_nl = raw.rfind(b"\n", 0, trimmed_end)
    if last_nl <= nl0:
        return []
    is_list = first == b"["
    matches = list(_TOP_LEVEL_LINE_RE.finditer(raw, nl0, last_nl))
    total = len(matches)
    spans: list[tuple[int, int]] = []
    append = spans.append
    idx = 0
    while idx < total:
        match = matches[idx]
        line = match.group(0)
        closing: tuple[bytes, bytes] | None = (
            (b"  }", b"  },")
            if (line == b"  {" if is_list else line.startswith(b'  "') and line.endswith(b": {"))
            else (b"  ]", b"  ],")
            if is_list and line == b"  ["
            else None
        )
        if closing is not None:
            close_idx = idx + 1
            while close_idx < total and matches[close_idx].group(0) not in closing:
                close_idx += 1
            if close_idx < total:
                append((match.start(), matches[close_idx].end()))
                idx = close_idx + 1
            else:
                append((match.start(), trimmed_end))
                break
        else:
            if is_list or line.startswith(b'  "'):
                append((match.start(), match.end()))
            idx += 1
    return spans


def find_top_level_record_spans(
    lines: Sequence[str], *, is_dict_of_dicts: bool = False
) -> list[tuple[int, int]]:
    line_count = len(lines)
    if not line_count or lines[0] not in ("[", "{"):
        return []
    if lines[0] == "{" and not is_dict_of_dicts:
        return [(1, line_count)]
    spans: list[tuple[int, int]] = []
    idx, end, is_list = 1, line_count - 1, lines[0] == "["
    while idx < end:
        line = lines[idx]
        closing_tokens = (
            ("  }", "  },")
            if (line == "  {" if is_list else line.startswith('  "') and line.endswith(": {"))
            else ("  ]", "  ],")
            if is_list and line == "  ["
            else None
        )
        if closing_tokens:
            close_idx = next(
                (pos for pos in range(idx + 1, end) if lines[pos] in closing_tokens), end
            )
            spans.append((idx + 1, min(close_idx, end) + 1))
            idx = close_idx + 1
        else:
            if is_list or line.startswith('  "'):
                spans.append((idx + 1, idx + 1))
            idx += 1
    return spans


def index_record_field_lines(
    record_lines: Sequence[str], *, start_line: int, target_paths: AbstractSet[tuple[str, ...]]
) -> dict[str, int]:
    if not record_lines or not target_paths:
        return {}
    leaf_keys = frozenset(path_parts[-1] for path_parts in target_paths if path_parts)
    field_lines: dict[str, int] = {}

    def _join_path(parts: Sequence[str]) -> str:
        return "".join(
            part if (pos == 0 or part.startswith("[")) else f".{part}"
            for pos, part in enumerate(parts)
        )

    for line_no, path, slots, key, _, idx in _walk_json_lines(
        record_lines, start_line=start_line, allow_keyed_root=True
    ):
        if key is not None:
            if key in leaf_keys and (*path, key) in target_paths:
                field_lines.setdefault(_join_path((*slots, key)), line_no)
        elif idx is not None and tuple(path) in target_paths:
            field_lines.setdefault(f"{_join_path(slots)}[{idx}]", line_no)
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
    line_paths: dict[int, str] = {}

    def _join_path(parts: Sequence[str]) -> str:
        return "".join(
            part if (pos == 0 or part.startswith("[")) else f".{part}"
            for pos, part in enumerate(parts)
        )

    for line_no, _, slots, key, _, idx in _walk_json_lines(
        record_lines, start_line=start_line, allow_keyed_root=True
    ):
        if line_no not in target_lines:
            continue
        if key is not None:
            line_paths[line_no] = _join_path((*slots, key))
        elif idx is not None:
            line_paths[line_no] = f"{_join_path(slots)}[{idx}]"
    return line_paths


def _scalar_anchor(value: object) -> str | None:
    return (
        str(value) if type(value) is int else (value if isinstance(value, str) and value else None)
    )


def _anchor_priority(field_name: str, hash_roots: AbstractSet[str]) -> tuple[int, int, str]:
    is_hash = int(field_name in hash_roots or is_explicit_hash_field(field_name))
    lower_name = field_name.lower()
    tier = (
        0
        if lower_name == "id"
        else 1
        if lower_name.endswith(("id", "_id"))
        else 3
        if lower_name.endswith("hash")
        else 2
    )
    return (is_hash, tier, field_name)


def _unique_scalar_ids(rows: Sequence[dict[str, object]], column: str) -> list[str | None] | None:
    total = len(rows)
    needed = 0.95 * total
    seen: set[str] = set()
    values: list[str | None] = [None] * total
    missing_idx, missing_count = -1, 0
    all_positive_int, has_one, missing_is_absent = True, False, True
    for idx, row in enumerate(rows):
        if column not in row:
            missing_count += 1
            missing_idx = idx
            if missing_count > 1 and (total - missing_count) < needed:
                return None
            continue
        raw = row[column]
        if (key := _scalar_anchor(raw)) is None:
            missing_is_absent = False
            missing_count += 1
            missing_idx = idx
            if missing_count > 1 and (total - missing_count) < needed:
                return None
            continue
        if type(raw) is not int or raw <= 0:
            all_positive_int = False
        elif raw == 1:
            has_one = True
        if key in seen:
            return None
        seen.add(key)
        values[idx] = key
    if missing_count == 1 and missing_is_absent and all_positive_int and has_one and len(seen) >= 2:
        values[missing_idx] = "0"
        seen.add("0")
    return values if len(seen) >= needed else None


def _composite_anchor(columns: tuple[str, ...], row: dict[str, object]) -> tuple[str, ...] | None:
    parts: list[str] = []
    for col in columns:
        if (anchor := _scalar_anchor(row.get(col))) is None:
            return None
        parts.append(anchor)
    return tuple(parts)


def _unique_composite_ids(
    rows: Sequence[dict[str, object]],
    extractor: Callable[[dict[str, object]], tuple[str, ...] | None],
) -> list[str | None] | None:
    total = len(rows)
    needed = 0.95 * total
    seen: set[tuple[str, ...]] = set()
    values: list[str | None] = [None] * total
    missing = 0
    for idx, row in enumerate(rows):
        if (key := extractor(row)) is None:
            missing += 1
            if (total - missing) < needed:
                return None
            continue
        if key in seen:
            return None
        seen.add(key)
        values[idx] = ", ".join(key)
    return values if len(seen) >= needed else None


def resolve_record_ids(
    payload: object, *, hash_roots: AbstractSet[str] = frozenset()
) -> tuple[str | None, list[str | None], list[int]]:
    if isinstance(payload, dict):
        if payload and all(isinstance(val, dict) for val in payload.values()):
            keys = [str(key) for key in payload]
            counts = [len(cast("dict[str, object]", val)) for val in payload.values()]
            return None, list(keys), counts
        return None, [None], [len(payload)]
    if not isinstance(payload, list):
        return None, [], []
    total_items = len(payload)
    field_counts = [len(item) if isinstance(item, dict) else 0 for item in payload]
    dict_indices = [idx for idx, item in enumerate(payload) if isinstance(item, dict)]
    rows = [cast("dict[str, object]", payload[idx]) for idx in dict_indices]
    if not rows:
        return None, [None] * total_items, field_counts
    sample = rows if len(rows) <= 512 else (*rows[:256], *rows[-256:])
    all_keys = {key for row in sample for key in row}
    ordered_keys = sorted(all_keys, key=lambda name: _anchor_priority(name, hash_roots))
    non_unique: list[str] = []
    for key in ordered_keys:
        if key in hash_roots or is_explicit_hash_field(key):
            continue
        if (unique_ids := _unique_scalar_ids(rows, key)) is not None:
            out: list[str | None] = [None] * total_items
            for row_pos, item_idx in enumerate(dict_indices):
                out[item_idx] = unique_ids[row_pos]
            return key, out, field_counts
        non_unique.append(key)
    if 2 <= len(rows) <= 5_000:
        min_cov = 0.95 * len(rows)
        ranked: list[tuple[int, str]] = []
        for key in non_unique:
            scalars = [a for row in rows if (a := _scalar_anchor(row.get(key))) is not None]
            if len(scalars) >= min_cov and len(uniq := set(scalars)) > 1:
                ranked.append((len(uniq), key))
        ranked.sort(key=lambda item: (-item[0], _anchor_priority(item[1], hash_roots)))
        pool = [key for _, key in ranked[:10]]
        for arity, cols_pool in ((2, pool), (3, pool[:6])):
            for cols in itertools.combinations(cols_pool, arity):
                if (
                    comp_ids := _unique_composite_ids(rows, partial(_composite_anchor, cols))
                ) is not None:
                    comp_out: list[str | None] = [None] * total_items
                    for row_pos, item_idx in enumerate(dict_indices):
                        comp_out[item_idx] = comp_ids[row_pos]
                    return ", ".join(cols), comp_out, field_counts
    return None, [None] * total_items, field_counts


def extract_hash_root_fields(
    lines: Sequence[str],
    line_hashes: Sequence[tuple[int, str]],
) -> set[str]:
    roots: set[str] = set()
    total_lines = len(lines)
    if total_lines == 0 or not line_hashes:
        return roots
    for line_no, _ in line_hashes:
        idx = line_no - 1
        if idx < 0 or idx >= total_lines:
            continue
        while idx >= 0:
            ln = lines[idx]
            if ln.startswith('    "'):
                end_quote = ln.find('": ', 5)
                if end_quote != -1:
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
    starts = [span[0] for span in spans]
    ends = [span[1] for span in spans]
    first_idx = bisect_left(ends, start_line)
    last_idx = bisect_right(starts, end_line) - 1
    if first_idx >= len(spans) or last_idx < 0 or first_idx > last_idx:
        return start_line, end_line
    aligned_start = 1 if start_line <= 2 else min(start_line, spans[first_idx][0])
    if aligned_start <= 2:
        aligned_start = 1
    aligned_end = max(end_line, spans[last_idx][1])
    if aligned_end >= total_lines - 1:
        aligned_end = total_lines
    return max(1, aligned_start), min(total_lines, aligned_end)


def _find_record_byte_bounds(
    raw: bytes, hit_pos: int, *, is_list: bool, is_dict_of_dicts: bool
) -> tuple[int, int] | None:
    if not is_list and not is_dict_of_dicts:
        return (0, len(raw))
    raw_len = len(raw)
    line_end_pos = raw.find(b"\n", hit_pos)
    search_end = min(
        raw_len,
        max(hit_pos + 3, raw_len if line_end_pos == -1 else line_end_pos),
    )
    rec_start = -1
    while search_end > 0:
        cand = raw.rfind(b"\n  ", 0, search_end)
        if cand == -1:
            return None
        line_start = cand + 1
        if line_start + 2 >= raw_len or raw[line_start + 2] == 32:
            search_end = cand
            continue
        nl = raw.find(b"\n", line_start)
        line_end = raw_len if nl == -1 else nl
        line_bytes = raw[line_start:line_end]
        if line_bytes in (b"  }", b"  },", b"  ]", b"  ],"):
            search_end = cand
            continue
        rec_start = line_start
        break
    if rec_start == -1:
        return None
    first_nl = raw.find(b"\n", rec_start)
    first_end = raw_len if first_nl == -1 else first_nl
    first_line = raw[rec_start:first_end]
    if is_list:
        if first_line == b"  {":
            close_token = b"\n  }"
        elif first_line == b"  [":
            close_token = b"\n  ]"
        else:
            return (rec_start, first_end)
    elif first_line.startswith(b'  "') and first_line.endswith(b": {"):
        close_token = b"\n  }"
    else:
        return (rec_start, first_end)
    close_pos = raw.find(close_token, first_end)
    if close_pos == -1:
        return (rec_start, raw_len)
    close_nl = raw.find(b"\n", close_pos + 1)
    return (rec_start, raw_len if close_nl == -1 else close_nl)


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
    is_list = raw.startswith(b"[")
    haystack = raw.lower()
    raw_len = len(raw)
    pos = 0
    seen_starts: set[int] = set()
    matches: list[tuple[int, int, list[tuple[int, str]]]] = []
    capped = False
    while pos < raw_len:
        hit_pos = haystack.find(needle, pos)
        if hit_pos == -1:
            break
        bounds = _find_record_byte_bounds(
            raw, hit_pos, is_list=is_list, is_dict_of_dicts=is_dict_of_dicts
        )
        if bounds is None:
            pos = hit_pos + len(needle)
            continue
        rec_start, rec_end = bounds
        if hit_pos < rec_start or hit_pos > rec_end:
            pos = max(hit_pos + 1, rec_end + 1)
            continue
        if rec_start in seen_starts:
            pos = max(rec_end + 1, hit_pos + 1)
            continue
        if len(matches) >= max_matches:
            capped = True
            break
        seen_starts.add(rec_start)
        snippets: list[tuple[int, str]] = []
        snip_pos = hit_pos
        while snip_pos < rec_end and len(snippets) < max_snippets_per_record:
            ln_start = raw.rfind(b"\n", rec_start, snip_pos)
            ln_start = rec_start if ln_start == -1 else ln_start + 1
            ln_end = raw.find(b"\n", snip_pos, rec_end)
            ln_end = rec_end if ln_end == -1 else ln_end
            snippets.append((ln_start, raw[ln_start:ln_end].decode("utf-8", errors="replace")))
            next_search = ln_end + 1
            if next_search >= rec_end:
                break
            snip_pos = haystack.find(needle, next_search, rec_end)
            if snip_pos == -1:
                break
        matches.append((rec_start, rec_end, snippets))
        pos = max(rec_end + 1, hit_pos + 1)
    return matches, capped
