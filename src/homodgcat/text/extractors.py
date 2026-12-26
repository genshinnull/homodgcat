from __future__ import annotations

import codecs
import logging
import re
from collections.abc import Callable, Sequence
from itertools import compress, filterfalse, repeat
from typing import Protocol, cast

import msgspec
import pysubs2

from homodgcat.core.types import UTF8_BOM_BYTES, Locale, decode_json_bytes
from homodgcat.sources.base import read_bytes_batch
from homodgcat.sources.git_reader import GitSnapshotReader

logger = logging.getLogger(__name__)
_TEXTMAP_STR_DECODER = msgspec.json.Decoder(dict[str, str])

_TEXTMAP_PRIMARY_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^Text(?:Map)?CHS(?:_\d+)?\.json$"),
    "EN": re.compile(r"^Text(?:Map)?EN(?:_\d+)?\.json$"),
}
_TEXTMAP_MEDIUM_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"^(?:Text(?:Map)?_Medium_?CHS|Text(?:Map)?CHS_Medium)(?:_\d+)?\.json$"),
    "EN": re.compile(r"^(?:Text(?:Map)?_Medium_?EN|Text(?:Map)?EN_Medium)(?:_\d+)?\.json$"),
}
_LOCALE_SUFFIX_RE: dict[Locale, re.Pattern[str]] = {
    "CHS": re.compile(r"_CHS$", re.IGNORECASE),
    "EN": re.compile(r"_EN$", re.IGNORECASE),
}
_BRACKETED_ID_RE = re.compile(r"\[([^\[\]]+)\]")
_DUPLICATE_NUMBER_RE = re.compile(r"\s*\(\d+\)$")
_ANIME_HEADER_RE = re.compile(r"\A<!--\s*LANG:[^\n]*?-->[ \t]*\r?\n?")
_UTF8_MULTIBYTE_RE = re.compile(
    rb"(?:[\xc2-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]{2}"
    rb"|\xed[\x80-\x9f][\x80-\xbf]|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}"
    rb"|\xf4[\x80-\x8f][\x80-\xbf]{2})"
)


class FileReader(Protocol):
    def list_files(self, prefix: str | None = None) -> Sequence[str]: ...
    def read_bytes(self, path: str) -> bytes: ...


def _version_prefix(version_label: str | None) -> str:
    return f"[{version_label}] " if version_label is not None else ""


def _decode_text(
    raw: bytes, *, context: str, locale: Locale | None = None, version_label: str | None = None
) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        prefix = _version_prefix(version_label)
        fallbacks: list[tuple[str, bool]] = []
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            fallbacks.append(("utf-16", False))
        if not raw.startswith(UTF8_BOM_BYTES):
            fallbacks.append(("gb18030", locale == "EN"))
            if locale != "CHS" and _UTF8_MULTIBYTE_RE.search(raw) is None:
                fallbacks.append(("cp1252", False))
        for encoding, reject_cjk in fallbacks:
            try:
                decoded = raw.decode(encoding)
            except UnicodeDecodeError:
                continue
            has_control_chars = any(
                (ord(char) < 0x20 and char not in "\t\n\r") or 0x7F <= ord(char) <= 0x9F
                for char in decoded
            )
            if not has_control_chars and (not reject_cjk or cjk_ratio(decoded) == 0.0):
                logger.debug(
                    "%sDecoded non-UTF-8 %s using fallback encoding %s", prefix, context, encoding
                )
                return decoded.removeprefix("\ufeff")
        logger.warning(
            "%sInvalid UTF-8 bytes in %s; decoding with replacement characters", prefix, context
        )
        return raw.decode("utf-8", errors="replace").removeprefix("\ufeff")


def cjk_ratio(text: str) -> float:
    total_chars = cjk_chars = 0
    for char in text:
        if not char.isspace():
            total_chars += 1
            code_point = ord(char)
            cjk_chars += (
                0x4E00 <= code_point <= 0x9FFF
                or 0x3400 <= code_point <= 0x4DBF
                or 0xF900 <= code_point <= 0xFAFF
                or 0x20000 <= code_point <= 0x2A6DF
            )
    return (cjk_chars / total_chars) if total_chars else 0.0


def _best_candidate(candidates: Sequence[tuple[str, str]], locale: Locale) -> tuple[str, str, bool]:
    scored = [
        (
            2
            if not text.strip()
            else (0 if (ratio == 0.0 if locale == "EN" else ratio > 0.0) else 1),
            ratio if locale == "EN" else -ratio,
            path,
            text,
        )
        for path, text in candidates
        for ratio in (cjk_ratio(text),)
    ]
    best_tier = min(entry[0] for entry in scored)
    top_candidates = [entry for entry in scored if entry[0] == best_tier]
    _, _, chosen_path, chosen_text = min(top_candidates, key=lambda entry: (entry[1], entry[2]))
    normalized_texts = {
        entry[3].replace("\r\n", "\n").replace("\r", "\n").strip() for entry in top_candidates
    }
    return chosen_path, chosen_text, len(normalized_texts) > 1


def _strip_locale_suffix(stem: str, locale: Locale) -> str:
    return _LOCALE_SUFFIX_RE[locale].sub("", stem)


def _decode_cached(
    reader: FileReader,
    paths: Sequence[str],
    cache: dict[str, str] | None,
    decoder: Callable[[bytes, str], str],
) -> list[str]:
    git_reader = reader if (cache is not None and isinstance(reader, GitSnapshotReader)) else None
    blob_oids = [git_reader.blob_oid(path) if git_reader is not None else None for path in paths]
    misses = [
        idx for idx, oid in enumerate(blob_oids) if cache is None or oid is None or oid not in cache
    ]
    decoded_by_idx: dict[int, str] = {}
    if misses:
        for idx, raw in zip(
            misses, read_bytes_batch(reader, [paths[idx] for idx in misses]), strict=True
        ):
            text = decoded_by_idx[idx] = decoder(raw, paths[idx])
            if cache is not None and (oid := blob_oids[idx]) is not None:
                cache[oid] = text
    if cache is None:
        return [decoded_by_idx[idx] for idx in range(len(paths))]
    return [
        decoded_by_idx[idx] if idx in decoded_by_idx or oid is None else cache[oid]
        for idx, oid in enumerate(blob_oids)
    ]


def _decode_textmap(raw: bytes, path: str, version_label: str) -> dict[str, str]:
    try:
        return _TEXTMAP_STR_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
    except msgspec.ValidationError, msgspec.DecodeError:
        parsed = decode_json_bytes(raw, context=path, version_label=version_label)
        if isinstance(parsed, dict):
            return {
                key: value
                for key, value in cast("dict[str, object]", parsed).items()
                if isinstance(value, str)
            }
        if parsed is not None:
            logger.warning(
                "[%s] Expected JSON object in %s, got %s",
                version_label,
                path,
                type(parsed).__name__,
            )
        return {}


def _list_textmap_paths(reader: FileReader, locale: Locale) -> tuple[list[str], list[str]]:
    primary_re, medium_re = _TEXTMAP_PRIMARY_RE[locale], _TEXTMAP_MEDIUM_RE[locale]
    primary_paths: list[str] = []
    medium_paths: list[str] = []
    for path in sorted(reader.list_files("TextMap")):
        parts = path.split("/")
        if len(parts) < 2 or parts[0] != "TextMap":
            continue
        if primary_re.match(parts[-1]):
            primary_paths.append(path)
        elif medium_re.match(parts[-1]):
            medium_paths.append(path)
    return primary_paths, medium_paths


def _merge_textmap_blobs(
    primary_paths: Sequence[str],
    medium_paths: Sequence[str],
    blobs_by_path: dict[str, bytes],
    locale: Locale,
    version_label: str,
) -> dict[str, str]:
    result: dict[str, str] = {}
    for paths, warn_fmt in (
        (
            primary_paths,
            "[%s] Duplicate primary TextMap key %s (%s) differs in %s; keeping earlier",
        ),
        (
            medium_paths,
            "[%s] TextMap key %s (%s) differs in medium file %s; keeping primary",
        ),
    ):
        for path in paths:
            decoded = _decode_textmap(blobs_by_path[path], path, version_label)
            if not result:
                result = decoded
            elif decoded.keys().isdisjoint(result):
                if len(decoded) > len(result):
                    decoded.update(result)
                    result = decoded
                else:
                    result.update(decoded)
            else:
                for key, value in decoded.items():
                    if key in result:
                        if result[key] != value:
                            logger.warning(warn_fmt, version_label, key, locale, path)
                    else:
                        result[key] = value
    return result


def extract_textmap(reader: FileReader, locale: Locale, *, version_label: str) -> dict[str, str]:
    primary_paths, medium_paths = _list_textmap_paths(reader, locale)
    if not (all_paths := [*primary_paths, *medium_paths]):
        return {}
    blobs = read_bytes_batch(reader, all_paths)
    blobs_by_path = dict(zip(all_paths, blobs, strict=True))
    return _merge_textmap_blobs(primary_paths, medium_paths, blobs_by_path, locale, version_label)


def _detect_textmap_line_format(blob: bytes) -> tuple[bytes, bytes] | None:
    raw = blob.removeprefix(UTF8_BOM_BYTES)
    if raw.startswith(b"{\r\n"):
        nl, start = b"\r\n", 3
    elif raw.startswith(b"{\n"):
        nl, start = b"\n", 2
    else:
        return None
    end_nl = raw.find(nl, start)
    if end_nl == -1:
        return None
    first_line = raw[start:end_nl]
    quote_pos = first_line.find(b'"')
    if quote_pos <= 0 or first_line[:quote_pos].strip(b" \t"):
        return None
    return nl, first_line[:quote_pos]


_CHUNK_DIFF_MIN_BYTES = 4_000_000
_CHUNK_ANCHOR_BY_LOCALE: dict[Locale, bytes] = {
    "CHS": b'\xe3\x80\x82",',
    "EN": b'.",',
}
type _ChunkPathEntry = tuple[bytes, bytes, bytes, int, dict[bytes, int], bytes]


def _extract_textmap_entry_lines(blob: bytes, nl: bytes, indent: bytes) -> list[bytes] | None:
    sep = nl + indent
    lines = blob.split(sep)
    count = len(lines)
    if count < 2:
        return None
    head = lines[0]
    if head != b"{" and head != UTF8_BOM_BYTES + b"{":
        return None
    tail = lines[-1].rstrip(b" \t\r\n")
    suffix = nl + b"}"
    if not tail.endswith(suffix):
        return None
    last_entry = tail[: -len(suffix)]
    if not last_entry:
        return None
    if not last_entry.endswith(b","):
        last_entry = last_entry + b","
    if count == 2:
        return [last_entry]
    lines[0] = last_entry
    lines.pop()
    return lines


def _detect_textmap_order(blob: bytes, sep: bytes) -> int:
    pos = blob.find(sep)
    if pos == -1:
        return 0
    seplen = len(sep)
    keys: list[bytes] = []
    end_limit = min(len(blob), pos + 16384)
    for _ in range(16):
        start = pos + seplen
        if start >= end_limit or blob[start] != 34:
            break
        q_end = blob.find(b'":', start + 1, start + 32)
        if q_end == -1:
            break
        keys.append(blob[start + 1 : q_end])
        pos = blob.find(sep, q_end + 2, end_limit)
        if pos == -1:
            break
    key_count = len(keys)
    if key_count < 8:
        return 0
    if all(keys[idx] < keys[idx + 1] for idx in range(key_count - 1)):
        return 1
    if all(key.isdigit() for key in keys):
        int_keys = [int(key) for key in keys]
        if all(int_keys[idx] < int_keys[idx + 1] for idx in range(key_count - 1)):
            return 2
    return 0


def _split_textmap_chunks(
    blob: bytes, nl: bytes, indent: bytes, tail_tok: bytes
) -> tuple[list[bytes], bytes] | None:
    sep = nl + indent
    start = 3 if blob.startswith(UTF8_BOM_BYTES) else 0
    prefix = b"{" + sep
    if not blob.startswith(prefix, start):
        return None
    chunks = blob.split(tail_tok + sep)
    if len(chunks) < 256:
        return None
    body_start = start + len(prefix)
    if len(chunks[0]) < body_start:
        return None
    chunks[0] = chunks[0][body_start:]
    tail = chunks[-1].rstrip(b" \t\r\n")
    suffix = nl + b"}"
    if not tail.endswith(suffix):
        return None
    last_chunk = tail[: -len(suffix)]
    if not last_chunk:
        return None
    if not last_chunk.endswith(b","):
        last_chunk = last_chunk + b","
    chunks.pop()
    return chunks, last_chunk


def _has_exact_single_line_entries(blob: bytes, nl: bytes, indent: bytes, expected: int) -> bool:
    start = 3 if blob.startswith(UTF8_BOM_BYTES) else 0
    end = len(blob)
    while end > start and blob[end - 1] in (32, 9, 13, 10):
        end -= 1
    sep = nl + indent
    prefix = b"{" + sep
    suffix = nl + b"}"
    if not blob.startswith(prefix, start) or not blob.endswith(suffix, start, end):
        return False
    body_start = start + len(prefix)
    body_end = end - len(suffix)
    if body_end <= body_start or blob[body_start] != 34:
        return False
    if blob[body_end - 1] != 34 and not (
        body_end - 2 >= body_start and blob[body_end - 2 : body_end] == b'",'
    ):
        return False
    n_sep = blob.count(sep, body_start, body_end)
    return (
        n_sep + 1 == expected
        and blob.count(b"\n", body_start, body_end) == n_sep
        and blob.count(b'",' + sep + b'"', body_start, body_end) == n_sep
    )


def _expand_chunk_entry_to_lines(entry: _ChunkPathEntry) -> dict[bytes, int]:
    nl, indent, tail_tok, _, chunk_dict, last_chunk = entry
    sep = nl + indent
    anchor = tail_tok + sep
    lines = (anchor.join(chunk_dict) + tail_tok).split(sep) if chunk_dict else []
    lines.extend(last_chunk.split(sep))
    return dict.fromkeys(lines, 0)


def _decode_json_lines(lines: Sequence[bytes] | set[bytes]) -> dict[str, str] | None:
    if not lines:
        return {}
    try:
        return _TEXTMAP_STR_DECODER.decode(b"{" + b"".join(lines)[:-1] + b"}")
    except msgspec.DecodeError, msgspec.ValidationError:
        return None


class TextMapDeltaState:
    __slots__ = (
        "all_keys",
        "chunks_by_path",
        "has_lines",
        "lines_by_path",
        "oid_by_path",
        "prev_raw",
    )

    def __init__(self) -> None:
        self.has_lines: bool = False
        self.lines_by_path: dict[str, dict[bytes, int]] = {}
        self.chunks_by_path: dict[str, _ChunkPathEntry] = {}
        self.oid_by_path: dict[str, str] = {}
        self.all_keys: set[str] | None = None
        self.prev_raw: dict[str, str] | None = None


def _seed_delta_state(
    state: TextMapDeltaState,
    locale: Locale,
    all_paths: Sequence[str],
    blobs_by_path: dict[str, bytes],
    raw_dict: dict[str, str],
    cur_oids: dict[str, str],
) -> None:
    state.all_keys = set(raw_dict)
    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
    if len(all_paths) == 1:
        path = all_paths[0]
        blob = blobs_by_path[path]
        if (
            len(blob) >= _CHUNK_DIFF_MIN_BYTES
            and (fmt := _detect_textmap_line_format(blob)) is not None
            and (order := _detect_textmap_order(blob, fmt[0] + fmt[1])) != 0
            and _has_exact_single_line_entries(blob, fmt[0], fmt[1], len(raw_dict))
        ):
            nl, indent = fmt
            tail_tok = _CHUNK_ANCHOR_BY_LOCALE[locale]
            if (split_res := _split_textmap_chunks(blob, nl, indent, tail_tok)) is not None:
                chunk_list, last_chunk = split_res
                chunk_dict = dict.fromkeys(chunk_list, 0)
                if len(chunk_dict) == len(chunk_list):
                    state.has_lines = True
                    state.lines_by_path = {}
                    state.chunks_by_path = {
                        path: (nl, indent, tail_tok, order, chunk_dict, last_chunk)
                    }
                    state.prev_raw = None
                    return

    per_path: dict[str, dict[bytes, int]] = {}
    total_lines = 0
    ok = bool(all_paths)
    for path in all_paths:
        blob = blobs_by_path[path]
        if (fmt := _detect_textmap_line_format(blob)) is None:
            ok = False
            break
        nl, indent = fmt
        lines = _extract_textmap_entry_lines(blob, nl, indent)
        if lines is None or not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in lines):
            ok = False
            break
        line_dict = dict.fromkeys(lines, 0)
        if len(line_dict) != len(lines):
            ok = False
            break
        per_path[path] = line_dict
        total_lines += len(line_dict)
    if ok:
        if total_lines == len(raw_dict):
            union_ok = True
        elif total_lines > len(raw_dict) and len(per_path) > 1:
            merged_keys: set[bytes] = set()
            for ld in per_path.values():
                merged_keys.update(ld)
            union_ok = len(merged_keys) == len(raw_dict)
        else:
            union_ok = False
        if union_ok:
            state.has_lines = True
            state.lines_by_path = per_path
            state.chunks_by_path = {}
            state.prev_raw = None
            return
    state.has_lines = False
    state.lines_by_path = {}
    state.chunks_by_path = {}
    state.prev_raw = raw_dict


def _reconstruct_prev_raw(state: TextMapDeltaState) -> dict[str, str]:
    if state.prev_raw is not None:
        return state.prev_raw
    line_dicts: list[dict[bytes, int]] = list(state.lines_by_path.values())
    for chunk_entry in state.chunks_by_path.values():
        line_dicts.append(_expand_chunk_entry_to_lines(chunk_entry))
    if not line_dicts:
        return {}
    if len(line_dicts) == 1:
        unique_lines: Sequence[bytes] | set[bytes] = list(line_dicts[0])
    else:
        merged: set[bytes] = set()
        for ld in line_dicts:
            merged.update(ld)
        unique_lines = merged
    decoded = _decode_json_lines(unique_lines)
    return decoded if decoded is not None else {}


def _try_chunk_delta(
    state: TextMapDeltaState,
    path: str,
    blob: bytes,
    cur_oids: dict[str, str],
) -> tuple[bool, set[str], dict[str, str]] | None:
    assert state.all_keys is not None
    prev_nl, prev_indent, tail_tok, prev_order, prev_cd, prev_last = state.chunks_by_path[path]
    if (fmt := _detect_textmap_line_format(blob)) is None or fmt != (prev_nl, prev_indent):
        return None
    sep = prev_nl + prev_indent
    if _detect_textmap_order(blob, sep) != prev_order:
        return None
    if (split_res := _split_textmap_chunks(blob, prev_nl, prev_indent, tail_tok)) is None:
        return None
    cur_main, cur_last = split_res
    rem_cd = prev_cd.copy()
    add_c = list(compress(cur_main, map(rem_cd.pop, cur_main, repeat(1))))
    if len(add_c) > len(cur_main) // 3:
        return None
    if len(add_c) > 1 and len(set(add_c)) != len(add_c):
        return None
    if add_c and not prev_cd.keys().isdisjoint(add_c):
        return None
    anchor = tail_tok + sep
    add_lines = (anchor.join(add_c) + tail_tok).split(sep) if add_c else []
    rem_lines = (anchor.join(rem_cd) + tail_tok).split(sep) if rem_cd else []
    if cur_last != prev_last:
        add_lines.extend(cur_last.split(sep))
        rem_lines.extend(prev_last.split(sep))
    if rem_lines and add_lines:
        rld = dict.fromkeys(rem_lines, 0)
        add_l = list(compress(add_lines, map(rld.pop, add_lines, repeat(1))))
        rem_set = set(rld)
    else:
        add_l = add_lines
        rem_set = set(rem_lines)
    add_set = set(add_l)
    if len(add_set) != len(add_l):
        return None
    if not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in add_set):
        return None
    add_d = _decode_json_lines(add_set)
    rem_d = _decode_json_lines(rem_set)
    if (
        add_d is None
        or rem_d is None
        or len(add_d) != len(add_set)
        or len(rem_d) != len(rem_set)
        or not (
            add_d.keys().isdisjoint(state.all_keys)
            if not rem_d
            else (add_d.keys() - rem_d.keys()).isdisjoint(state.all_keys)
        )
    ):
        return None
    removed_keys = rem_d.keys() - add_d.keys()
    rem_get = rem_d.get
    changed_raw = {key: val for key, val in add_d.items() if rem_get(key) != val}
    if rem_cd:
        for chunk in rem_cd:
            del prev_cd[chunk]
    if add_c:
        prev_cd.update(dict.fromkeys(add_c, 0))
    state.chunks_by_path[path] = (prev_nl, prev_indent, tail_tok, prev_order, prev_cd, cur_last)
    if removed_keys:
        state.all_keys -= removed_keys
    if add_d:
        state.all_keys.update(add_d)
    state.oid_by_path = cur_oids if len(cur_oids) == 1 else {}
    state.prev_raw = None
    return True, removed_keys, changed_raw


def extract_textmap_delta(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    state: TextMapDeltaState,
) -> tuple[bool, set[str], dict[str, str]]:
    primary_paths, medium_paths = _list_textmap_paths(reader, locale)
    all_paths = [*primary_paths, *medium_paths]
    if not all_paths:
        if state.all_keys is not None:
            removed = state.all_keys
            state.has_lines = False
            state.lines_by_path = {}
            state.chunks_by_path = {}
            state.oid_by_path = {}
            state.all_keys = set()
            state.prev_raw = {}
            return True, removed, {}
        state.all_keys = set()
        state.prev_raw = {}
        return False, set(), {}

    git_reader = reader if isinstance(reader, GitSnapshotReader) else None
    cur_oids = (
        {p: oid for p in all_paths if (oid := git_reader.blob_oid(p)) is not None}
        if git_reader is not None
        else {}
    )
    if (
        state.all_keys is not None
        and len(cur_oids) == len(all_paths)
        and cur_oids == state.oid_by_path
    ):
        return True, set(), {}

    blobs_by_path: dict[str, bytes] = {}
    if (
        state.has_lines
        and state.all_keys is not None
        and len(all_paths) == 1
        and len(state.chunks_by_path) == 1
        and not state.lines_by_path
        and (single_path := all_paths[0]) in state.chunks_by_path
    ):
        single_blob = read_bytes_batch(reader, [single_path])[0]
        blobs_by_path[single_path] = single_blob
        if (chunk_res := _try_chunk_delta(state, single_path, single_blob, cur_oids)) is not None:
            return chunk_res

    if (
        state.has_lines
        and state.all_keys is not None
        and (state.lines_by_path or state.chunks_by_path)
    ):
        if state.chunks_by_path:
            for c_path, c_entry in state.chunks_by_path.items():
                state.lines_by_path[c_path] = _expand_chunk_entry_to_lines(c_entry)
            state.chunks_by_path.clear()
        unchanged_paths = {
            p
            for p in all_paths
            if p in state.lines_by_path
            and (oid := cur_oids.get(p)) is not None
            and oid == state.oid_by_path.get(p)
        }
        paths_to_read = [
            p for p in all_paths if p not in unchanged_paths and p not in blobs_by_path
        ]
        if paths_to_read:
            blobs_by_path.update(
                zip(paths_to_read, read_bytes_batch(reader, paths_to_read), strict=True)
            )
        paths_to_process = [p for p in all_paths if p not in unchanged_paths]
        per_path_updates: dict[
            str, tuple[list[bytes], dict[bytes, int], dict[bytes, int] | None]
        ] = {}
        all_add_set: set[bytes] = set()
        all_rem_set: set[bytes] = set()
        ok = True
        for path in paths_to_process:
            blob = blobs_by_path[path]
            if (fmt := _detect_textmap_line_format(blob)) is None:
                ok = False
                break
            nl, indent = fmt
            cur_lines = _extract_textmap_entry_lines(blob, nl, indent)
            if cur_lines is None:
                ok = False
                break
            prev_dict = state.lines_by_path.get(path)
            if prev_dict is None:
                new_dict = dict.fromkeys(cur_lines, 0)
                if len(new_dict) != len(cur_lines):
                    ok = False
                    break
                add_l = cur_lines
                rem_d: dict[bytes, int] = {}
                per_path_updates[path] = (add_l, rem_d, new_dict)
            else:
                rem_d = prev_dict.copy()
                add_l = list(compress(cur_lines, map(rem_d.pop, cur_lines, repeat(1))))
                if len(add_l) > (len(cur_lines) * 9) // 10:
                    ok = False
                    break
                if len(add_l) > 1 and len(set(add_l)) != len(add_l):
                    ok = False
                    break
                if add_l and not prev_dict.keys().isdisjoint(add_l):
                    ok = False
                    break
                per_path_updates[path] = (add_l, rem_d, None)
            all_add_set.update(add_l)
            all_rem_set.update(rem_d)
        if ok:
            cur_path_set = set(all_paths)
            dropped_paths = [p for p in state.lines_by_path if p not in cur_path_set]
            for path in dropped_paths:
                all_rem_set.update(state.lines_by_path[path])
            if len(state.lines_by_path) > 1 or len(all_paths) > 1:
                raw_add_set = all_add_set
                if all_add_set:
                    filtered_add = all_add_set
                    for prev_d in state.lines_by_path.values():
                        if not filtered_add:
                            break
                        filtered_add = set(filterfalse(prev_d.__contains__, filtered_add))
                    all_add_set = filtered_add
                if all_rem_set:
                    all_rem_set -= raw_add_set
                    for path in unchanged_paths:
                        if not all_rem_set:
                            break
                        all_rem_set = set(
                            filterfalse(state.lines_by_path[path].__contains__, all_rem_set)
                        )
                    for path, (_, rem_d, new_dict) in per_path_updates.items():
                        if not all_rem_set:
                            break
                        if new_dict is not None:
                            all_rem_set = set(filterfalse(new_dict.__contains__, all_rem_set))
                        else:
                            prev_d = state.lines_by_path[path]
                            surviving = all_rem_set.intersection(prev_d)
                            if surviving and rem_d:
                                surviving = set(filterfalse(rem_d.__contains__, surviving))
                            if surviving:
                                all_rem_set.difference_update(surviving)
            elif moved := (all_add_set & all_rem_set):
                all_add_set -= moved
                all_rem_set -= moved
            if all(ln and ln[0] == 34 and ln[-1] == 44 for ln in all_add_set):
                add_d = _decode_json_lines(all_add_set)
                rem_d_dec = _decode_json_lines(all_rem_set)
                if (
                    add_d is not None
                    and rem_d_dec is not None
                    and len(add_d) == len(all_add_set)
                    and len(rem_d_dec) == len(all_rem_set)
                    and (
                        add_d.keys().isdisjoint(state.all_keys)
                        if not rem_d_dec
                        else (add_d.keys() - rem_d_dec.keys()).isdisjoint(state.all_keys)
                    )
                ):
                    removed_keys = rem_d_dec.keys() - add_d.keys()
                    rem_get = rem_d_dec.get
                    changed_raw = {k: v for k, v in add_d.items() if rem_get(k) != v}
                    for path in dropped_paths:
                        del state.lines_by_path[path]
                    for path, (add_l, rem_d, new_dict) in per_path_updates.items():
                        if new_dict is not None:
                            state.lines_by_path[path] = new_dict
                        else:
                            line_dict = state.lines_by_path[path]
                            if rem_d:
                                for ln in rem_d:
                                    del line_dict[ln]
                            if add_l:
                                line_dict.update(dict.fromkeys(add_l, 0))
                    if removed_keys:
                        state.all_keys -= removed_keys
                    if add_d:
                        state.all_keys.update(add_d)
                    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
                    state.prev_raw = None
                    if (
                        len(all_paths) == 1
                        and len(state.lines_by_path) == 1
                        and (s_path := all_paths[0]) in blobs_by_path
                        and len(s_blob := blobs_by_path[s_path]) >= _CHUNK_DIFF_MIN_BYTES
                        and (s_fmt := _detect_textmap_line_format(s_blob)) is not None
                        and (s_ord := _detect_textmap_order(s_blob, s_fmt[0] + s_fmt[1])) != 0
                        and (
                            s_split := _split_textmap_chunks(
                                s_blob, s_fmt[0], s_fmt[1], _CHUNK_ANCHOR_BY_LOCALE[locale]
                            )
                        )
                        is not None
                    ):
                        s_chunks, s_last = s_split
                        s_cd = dict.fromkeys(s_chunks, 0)
                        if len(s_cd) == len(s_chunks):
                            state.chunks_by_path[s_path] = (
                                s_fmt[0],
                                s_fmt[1],
                                _CHUNK_ANCHOR_BY_LOCALE[locale],
                                s_ord,
                                s_cd,
                                s_last,
                            )
                            state.lines_by_path.clear()
                    return True, removed_keys, changed_raw

    missing_paths = [p for p in all_paths if p not in blobs_by_path]
    if missing_paths:
        blobs_by_path.update(
            zip(missing_paths, read_bytes_batch(reader, missing_paths), strict=True)
        )
    raw_dict = _merge_textmap_blobs(
        primary_paths, medium_paths, blobs_by_path, locale, version_label
    )
    if state.all_keys is not None:
        prev_raw = _reconstruct_prev_raw(state)
        prev_get = prev_raw.get
        changed_raw = {key: value for key, value in raw_dict.items() if prev_get(key) != value}
        n_new = sum(1 for key in changed_raw if key not in prev_raw)
        if len(prev_raw) - len(raw_dict) + n_new > 0:
            removed_keys = prev_raw.keys() - raw_dict.keys()
        else:
            removed_keys = set()
        _seed_delta_state(state, locale, all_paths, blobs_by_path, raw_dict, cur_oids)
        return True, removed_keys, changed_raw
    _seed_delta_state(state, locale, all_paths, blobs_by_path, raw_dict, cur_oids)
    return False, set(), raw_dict


def parse_supplementary_readable_key(filename: str, locale: Locale) -> str | None:
    if not filename.lower().endswith(".txt") or not (
        matches := _BRACKETED_ID_RE.findall(filename[:-4])
    ):
        return None
    stripped = _DUPLICATE_NUMBER_RE.sub("", matches[-1].strip()).strip()
    return _strip_locale_suffix(stripped, locale).strip() or None


def strip_anime_book_header(text: str) -> str:
    return _ANIME_HEADER_RE.sub("", text.removeprefix("\ufeff"), count=1)


def _extract_readable(
    reader: FileReader,
    locale: Locale,
    version_label: str,
    cache: dict[str, str] | None,
    is_supplementary: bool,
) -> dict[str, str]:
    prefixes = (
        (f"{locale}/", f"Readable/{locale}/") if is_supplementary else (f"Readable/{locale}/",)
    )
    raw_paths = reader.list_files() if is_supplementary else reader.list_files(f"Readable/{locale}")
    entries: list[tuple[str, str]] = []
    for path in sorted(raw_paths):
        if not path.startswith(prefixes) or not path.lower().endswith(".txt"):
            continue
        filename = path.rsplit("/", 1)[-1]
        if is_supplementary:
            if (text_key := parse_supplementary_readable_key(filename, locale)) is None:
                logger.warning(
                    "[%s] Skipping supplementary Readable without bracketed ID: %s",
                    version_label,
                    path,
                )
                continue
        elif not (text_key := _strip_locale_suffix(filename[:-4], locale)):
            continue
        entries.append((text_key, path))

    def _decode_entry(raw: bytes, path: str) -> str:
        text = _decode_text(raw, context=path, locale=locale, version_label=version_label)
        return strip_anime_book_header(text) if is_supplementary else text

    contents = _decode_cached(reader, [path for _, path in entries], cache, _decode_entry)
    by_key: dict[str, list[tuple[str, str]]] = {}
    for (text_key, path), content in zip(entries, contents, strict=True):
        by_key.setdefault(text_key, []).append((path, content))
    label = "Supplementary" if is_supplementary else "Official"
    result: dict[str, str] = {}
    for text_key, candidates in by_key.items():
        if len(candidates) == 1:
            result[text_key] = candidates[0][1]
        else:
            chosen_path, chosen_text, is_ambiguous = _best_candidate(candidates, locale)
            (logger.warning if is_ambiguous else logger.debug)(
                "[%s] %s Readable collision for (%s, %s) among %s; selected %s",
                version_label,
                label,
                locale,
                text_key,
                [path for path, _ in candidates],
                chosen_path,
            )
            result[text_key] = chosen_text
    return result


def extract_readable_official(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    blob_cache: dict[str, str] | None = None,
) -> dict[str, str]:
    return _extract_readable(reader, locale, version_label, blob_cache, False)


def extract_readable_supplementary(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    blob_cache: dict[str, str] | None = None,
) -> dict[str, str]:
    return _extract_readable(reader, locale, version_label, blob_cache, True)


def parse_subtitle_srt(
    raw: bytes,
    *,
    context: str = "<subtitle>",
    locale: Locale | None = None,
    version_label: str | None = None,
) -> str:
    text = _decode_text(raw, context=context, locale=locale, version_label=version_label)
    if not text.strip():
        return ""
    try:
        subs = pysubs2.SSAFile.from_string(text, format_="srt")
    except (pysubs2.Pysubs2Error, ValueError) as exc:
        logger.warning(
            "%sFailed to parse subtitle %s via pysubs2: %s",
            _version_prefix(version_label),
            context,
            exc,
        )
        return ""
    return "\n".join(
        line for event in subs for line in event.plaintext.splitlines() if line.strip()
    )


def extract_subtitle(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    blob_cache: dict[str, str] | None = None,
) -> dict[str, str]:
    prefix = f"Subtitle/{locale}/"
    by_stem: dict[str, tuple[int, str]] = {}
    for path in sorted(reader.list_files(f"Subtitle/{locale}")):
        if not path.startswith(prefix):
            continue
        filename = path.rsplit("/", 1)[-1]
        lower_name = filename.lower()
        priority = 0 if lower_name.endswith(".srt") else 1 if lower_name.endswith(".txt") else -1
        if priority >= 0 and (
            (existing := by_stem.get(stem := filename[:-4])) is None or priority < existing[0]
        ):
            by_stem[stem] = (priority, path)
    by_key: dict[str, tuple[int, str]] = {}
    for stem, (priority, path) in sorted(by_stem.items()):
        if not (text_key := _strip_locale_suffix(stem, locale)):
            continue
        if (existing := by_key.get(text_key)) is None:
            by_key[text_key] = (priority, path)
        else:
            winner, loser = (
                (path, existing[1]) if (priority, path) < existing else (existing[1], path)
            )
            by_key[text_key] = min((priority, path), existing)
            logger.warning(
                "[%s] Subtitle key collision for (%s, %s): preferring %s over %s",
                version_label,
                locale,
                text_key,
                winner,
                loser,
            )
    sorted_items = sorted(by_key.items())
    contents = _decode_cached(
        reader,
        [path for _, (_, path) in sorted_items],
        blob_cache,
        lambda raw, path: parse_subtitle_srt(
            raw, context=path, locale=locale, version_label=version_label
        ),
    )
    return {
        text_key: content for (text_key, _), content in zip(sorted_items, contents, strict=True)
    }
