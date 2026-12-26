from __future__ import annotations

import codecs
import itertools
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import compress, repeat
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
_CHUNK_DIFF_MIN_BYTES = 4_000_000
_CHUNK_ANCHOR_BY_LOCALE: dict[Locale, bytes] = {"CHS": b'\xe3\x80\x82",', "EN": b'.",'}
type _ChunkPathEntry = tuple[bytes, bytes, bytes, int, dict[bytes, int], bytes]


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
        for enc, reject_cjk in fallbacks:
            try:
                decoded = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if not any(
                (ord(c) < 0x20 and c not in "\t\n\r") or 0x7F <= ord(c) <= 0x9F for c in decoded
            ) and (not reject_cjk or cjk_ratio(decoded) == 0.0):
                logger.debug(
                    "%sDecoded non-UTF-8 %s using fallback encoding %s", prefix, context, enc
                )
                return decoded.removeprefix("\ufeff")
        logger.warning(
            "%sInvalid UTF-8 bytes in %s; decoding with replacement characters", prefix, context
        )
        return raw.decode("utf-8", errors="replace").removeprefix("\ufeff")


def cjk_ratio(text: str) -> float:
    total = cjk = 0
    for ch in text:
        if not ch.isspace():
            total += 1
            cp = ord(ch)
            cjk += (
                0x4E00 <= cp <= 0x9FFF
                or 0x3400 <= cp <= 0x4DBF
                or 0xF900 <= cp <= 0xFAFF
                or 0x20000 <= cp <= 0x2A6DF
            )
    return cjk / total if total else 0.0


def _best_candidate(candidates: Sequence[tuple[str, str]], locale: Locale) -> tuple[str, str, bool]:
    scored = [
        (
            2 if not t.strip() else (0 if (r == 0.0 if locale == "EN" else r > 0.0) else 1),
            r if locale == "EN" else -r,
            p,
            t,
        )
        for p, t in candidates
        for r in (cjk_ratio(t),)
    ]
    best = min(e[0] for e in scored)
    top = [e for e in scored if e[0] == best]
    _, _, path, text = min(top, key=lambda e: (e[1], e[2]))
    return (
        path,
        text,
        len({e[3].replace("\r\n", "\n").replace("\r", "\n").strip() for e in top}) > 1,
    )


def _strip_locale_suffix(stem: str, locale: Locale) -> str:
    return _LOCALE_SUFFIX_RE[locale].sub("", stem)


def _decode_cached(
    reader: FileReader,
    paths: Sequence[str],
    cache: dict[str, str] | None,
    decoder: Callable[[bytes, str], str],
) -> list[str]:
    git_rd = reader if (cache is not None and isinstance(reader, GitSnapshotReader)) else None
    oids = [git_rd.blob_oid(p) if git_rd is not None else None for p in paths]
    misses = [i for i, oid in enumerate(oids) if cache is None or oid is None or oid not in cache]
    decoded: dict[int, str] = {}
    if misses:
        for i, raw in zip(
            misses, read_bytes_batch(reader, [paths[i] for i in misses]), strict=True
        ):
            decoded[i] = text = decoder(raw, paths[i])
            if cache is not None and (oid := oids[i]) is not None:
                cache[oid] = text
    return [
        decoded[i] if (cache is None or i in decoded or oid is None) else cache[oid]
        for i, oid in enumerate(oids)
    ]


def _decode_textmap(raw: bytes, path: str, version_label: str) -> dict[str, str]:
    try:
        return _TEXTMAP_STR_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
    except msgspec.ValidationError, msgspec.DecodeError:
        parsed = decode_json_bytes(raw, context=path, version_label=version_label)
        if isinstance(parsed, dict):
            return {
                k: v for k, v in cast("dict[str, object]", parsed).items() if isinstance(v, str)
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
    pre, mre = _TEXTMAP_PRIMARY_RE[locale], _TEXTMAP_MEDIUM_RE[locale]
    primary, medium = list[str](), list[str]()
    for p in sorted(reader.list_files("TextMap")):
        parts = p.split("/")
        if len(parts) >= 2 and parts[0] == "TextMap":
            if pre.match(parts[-1]):
                primary.append(p)
            elif mre.match(parts[-1]):
                medium.append(p)
    return primary, medium


def _merge_textmap_blobs(
    primary: Sequence[str],
    medium: Sequence[str],
    blobs: dict[str, bytes],
    locale: Locale,
    vlabel: str,
) -> dict[str, str]:
    res: dict[str, str] = {}
    for paths, fmt in (
        (primary, "[%s] Duplicate primary TextMap key %s (%s) differs in %s; keeping earlier"),
        (medium, "[%s] TextMap key %s (%s) differs in medium file %s; keeping primary"),
    ):
        for p in paths:
            dec = _decode_textmap(blobs[p], p, vlabel)
            if not res:
                res = dec
            elif dec.keys().isdisjoint(res):
                if len(dec) > len(res):
                    dec.update(res)
                    res = dec
                else:
                    res.update(dec)
            else:
                for k, v in dec.items():
                    if k not in res:
                        res[k] = v
                    elif res[k] != v:
                        logger.warning(fmt, vlabel, k, locale, p)
    return res


def extract_textmap(reader: FileReader, locale: Locale, *, version_label: str) -> dict[str, str]:
    primary, medium = _list_textmap_paths(reader, locale)
    if not (all_paths := [*primary, *medium]):
        return {}
    return _merge_textmap_blobs(
        primary,
        medium,
        dict(zip(all_paths, read_bytes_batch(reader, all_paths), strict=True)),
        locale,
        version_label,
    )


def _detect_line_format(blob: bytes) -> tuple[bytes, bytes] | None:
    raw = blob.removeprefix(UTF8_BOM_BYTES)
    nl, start = (
        (b"\r\n", 3)
        if raw.startswith(b"{\r\n")
        else (b"\n", 2)
        if raw.startswith(b"{\n")
        else (b"", 0)
    )
    if not nl or (end_nl := raw.find(nl, start)) == -1:
        return None
    first = raw[start:end_nl]
    q = first.find(b'"')
    return (nl, first[:q]) if q > 0 and not first[:q].strip(b" \t") else None


def _strip_json_frame(blob: bytes, nl: bytes, indent: bytes) -> tuple[int, int] | None:
    start, end = 3 if blob.startswith(UTF8_BOM_BYTES) else 0, len(blob)
    while end > start and blob[end - 1] in (32, 9, 13, 10):
        end -= 1
    pre, suf = b"{" + nl + indent, nl + b"}"
    if not blob.startswith(pre, start) or not blob.endswith(suf, start, end):
        return None
    bs, be = start + len(pre), end - len(suf)
    return (bs, be) if be > bs else None


def _split_framed(
    blob: bytes, nl: bytes, indent: bytes, delim: bytes, min_parts: int, *, strip_head: bool
) -> tuple[list[bytes], bytes] | None:
    if (bounds := _strip_json_frame(blob, nl, indent)) is None:
        return None
    parts, trim = blob.split(delim), len(blob) - bounds[1]
    if (
        len(parts) < min_parts
        or len(parts[-1]) <= trim
        or (strip_head and len(parts[0]) < bounds[0])
    ):
        return None
    if strip_head:
        parts[0] = parts[0][bounds[0] :]
    last = parts.pop()[:-trim]
    return parts, last if last.endswith(b",") else last + b","


def _blob_entry_lines(blob: bytes) -> list[bytes] | None:
    if (fmt := _detect_line_format(blob)) is None or (
        res := _split_framed(blob, fmt[0], fmt[1], fmt[0] + fmt[1], 2, strip_head=False)
    ) is None:
        return None
    parts, last = res
    parts[0] = last
    return parts


def _detect_order(blob: bytes, sep: bytes) -> int:
    pos, slen, keys = blob.find(sep), len(sep), list[bytes]()
    end = min(len(blob), pos + 16384) if pos != -1 else 0
    while pos != -1 and len(keys) < 16:
        s = pos + slen
        if s >= end or blob[s] != 34 or (q := blob.find(b'":', s + 1, s + 32)) == -1:
            break
        keys.append(blob[s + 1 : q])
        pos = blob.find(sep, q + 2, end)
    if len(keys) < 8:
        return 0
    if all(a < b for a, b in itertools.pairwise(keys)):
        return 1
    return (
        2
        if all(k.isdigit() for k in keys)
        and all(int(a) < int(b) for a, b in itertools.pairwise(keys))
        else 0
    )


def _has_exact_single_line_entries(blob: bytes, nl: bytes, indent: bytes, expected: int) -> bool:
    if (bounds := _strip_json_frame(blob, nl, indent)) is None:
        return False
    bs, be = bounds
    if blob[bs] != 34 or (blob[be - 1] != 34 and not (be - 2 >= bs and blob[be - 2 : be] == b'",')):
        return False
    sep = nl + indent
    n_sep = blob.count(sep, bs, be)
    return (
        n_sep + 1 == expected
        and blob.count(b"\n", bs, be) == n_sep
        and blob.count(b'",' + sep + b'"', bs, be) == n_sep
    )


def _expand_chunks(entry: _ChunkPathEntry) -> dict[bytes, int]:
    nl, indent, tail_tok, _, cd, last = entry
    sep = nl + indent
    lines = ((tail_tok + sep).join(cd) + tail_tok).split(sep) if cd else []
    lines.extend(last.split(sep))
    return dict.fromkeys(lines, 0)


def _decode_json_lines(lines: Sequence[bytes] | set[bytes]) -> dict[str, str] | None:
    if not lines:
        return {}
    try:
        return _TEXTMAP_STR_DECODER.decode(b"{" + b"".join(lines)[:-1] + b"}")
    except msgspec.DecodeError, msgspec.ValidationError:
        return None


def _try_build_chunk_entry(
    blob: bytes, locale: Locale, *, expected_entries: int | None = None
) -> _ChunkPathEntry | None:
    if (
        len(blob) < _CHUNK_DIFF_MIN_BYTES
        or (fmt := _detect_line_format(blob)) is None
        or (order := _detect_order(blob, fmt[0] + fmt[1])) == 0
        or (
            expected_entries is not None
            and not _has_exact_single_line_entries(blob, fmt[0], fmt[1], expected_entries)
        )
    ):
        return None
    tok = _CHUNK_ANCHOR_BY_LOCALE[locale]
    if (
        res := _split_framed(blob, fmt[0], fmt[1], tok + fmt[0] + fmt[1], 256, strip_head=True)
    ) is None:
        return None
    cd = dict.fromkeys(res[0], 0)
    return (fmt[0], fmt[1], tok, order, cd, res[1]) if len(cd) == len(res[0]) else None


def _diff_bytes(
    cur: list[bytes], prev: dict[bytes, int], max_num: int, max_den: int
) -> tuple[list[bytes], dict[bytes, int]] | None:
    rem = prev.copy()
    add = list(compress(cur, map(rem.pop, cur, repeat(1))))
    if (
        len(add) > (len(cur) * max_num) // max_den
        or (len(add) > 1 and len(set(add)) != len(add))
        or (add and not prev.keys().isdisjoint(add))
    ):
        return None
    return add, rem


@dataclass(slots=True)
class TextMapDeltaState:
    has_lines: bool = False
    lines_by_path: dict[str, dict[bytes, int]] = field(default_factory=dict)
    chunks_by_path: dict[str, _ChunkPathEntry] = field(default_factory=dict)
    oid_by_path: dict[str, str] = field(default_factory=dict)
    all_keys: set[str] | None = None
    prev_raw: dict[str, str] | None = None

    def reset(
        self,
        all_keys: set[str],
        oid_by_path: dict[str, str],
        prev_raw: dict[str, str] | None = None,
    ) -> None:
        self.has_lines, self.lines_by_path, self.chunks_by_path = False, {}, {}
        self.all_keys, self.oid_by_path, self.prev_raw = all_keys, oid_by_path, prev_raw


def _apply_decoded_delta(
    state: TextMapDeltaState,
    add_set: set[bytes],
    rem_set: set[bytes],
    cur_oids: dict[str, str],
    n_paths: int,
) -> tuple[set[str], dict[str, str]] | None:
    assert state.all_keys is not None
    if not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in add_set):
        return None
    add_d, rem_d = _decode_json_lines(add_set), _decode_json_lines(rem_set)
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
    removed, rget = rem_d.keys() - add_d.keys(), rem_d.get
    changed = {k: v for k, v in add_d.items() if rget(k) != v}
    state.all_keys -= removed
    state.all_keys.update(add_d)
    state.oid_by_path = cur_oids if len(cur_oids) == n_paths else {}
    state.prev_raw = None
    return removed, changed


def _seed_delta_state(
    state: TextMapDeltaState,
    locale: Locale,
    all_paths: Sequence[str],
    blobs: dict[str, bytes],
    raw_dict: dict[str, str],
    cur_oids: dict[str, str],
) -> None:
    state.reset(set(raw_dict), cur_oids if len(cur_oids) == len(all_paths) else {})
    if len(all_paths) == 1 and (
        entry := _try_build_chunk_entry(blobs[all_paths[0]], locale, expected_entries=len(raw_dict))
    ):
        state.has_lines, state.chunks_by_path = True, {all_paths[0]: entry}
        return
    per_path, total = dict[str, dict[bytes, int]](), 0
    for p in all_paths:
        if (
            (lines := _blob_entry_lines(blobs[p])) is None
            or not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in lines)
            or len(ld := dict.fromkeys(lines, 0)) != len(lines)
        ):
            break
        per_path[p] = ld
        total += len(ld)
    if (
        len(per_path) == len(all_paths)
        and per_path
        and (
            total == len(raw_dict)
            or (
                total > len(raw_dict)
                and len(per_path) > 1
                and len(set[bytes]().union(*per_path.values())) == len(raw_dict)
            )
        )
    ):
        state.has_lines, state.lines_by_path = True, per_path
    else:
        state.prev_raw = raw_dict


def _try_chunk_delta(
    state: TextMapDeltaState, path: str, blob: bytes, cur_oids: dict[str, str]
) -> tuple[bool, set[str], dict[str, str]] | None:
    nl, indent, tok, order, prev_cd, prev_last = state.chunks_by_path[path]
    sep = nl + indent
    if (
        _detect_line_format(blob) != (nl, indent)
        or _detect_order(blob, sep) != order
        or (split := _split_framed(blob, nl, indent, tok + sep, 256, strip_head=True)) is None
        or (cdiff := _diff_bytes(split[0], prev_cd, 1, 3)) is None
    ):
        return None
    add_c, rem_cd = cdiff
    anchor = tok + sep
    add_lines = (anchor.join(add_c) + tok).split(sep) if add_c else []
    rem_lines = (anchor.join(rem_cd) + tok).split(sep) if rem_cd else []
    if split[1] != prev_last:
        add_lines.extend(split[1].split(sep))
        rem_lines.extend(prev_last.split(sep))
    if rem_lines and add_lines:
        rld = dict.fromkeys(rem_lines, 0)
        add_l, rem_set = list(compress(add_lines, map(rld.pop, add_lines, repeat(1)))), set(rld)
    else:
        add_l, rem_set = add_lines, set(rem_lines)
    add_set = set(add_l)
    if (
        len(add_set) != len(add_l)
        or (delta := _apply_decoded_delta(state, add_set, rem_set, cur_oids, 1)) is None
    ):
        return None
    for c in rem_cd:
        del prev_cd[c]
    if add_c:
        prev_cd.update(dict.fromkeys(add_c, 0))
    state.chunks_by_path[path] = (nl, indent, tok, order, prev_cd, split[1])
    return True, delta[0], delta[1]


def _try_line_delta(
    state: TextMapDeltaState,
    locale: Locale,
    reader: FileReader,
    all_paths: Sequence[str],
    cur_oids: dict[str, str],
    blobs: dict[str, bytes],
) -> tuple[bool, set[str], dict[str, str]] | None:
    for p, ce in state.chunks_by_path.items():
        state.lines_by_path[p] = _expand_chunks(ce)
    state.chunks_by_path.clear()
    unchanged = {
        p
        for p in all_paths
        if p in state.lines_by_path and (o := cur_oids.get(p)) and o == state.oid_by_path.get(p)
    }
    if to_read := [p for p in all_paths if p not in unchanged and p not in blobs]:
        blobs.update(zip(to_read, read_bytes_batch(reader, to_read), strict=True))
    per_path: dict[str, tuple[list[bytes], dict[bytes, int], dict[bytes, int] | None]] = {}
    all_add, all_rem = set[bytes](), set[bytes]()
    for p in (p for p in all_paths if p not in unchanged):
        if (cur_lines := _blob_entry_lines(blobs[p])) is None:
            return None
        if (prev_d := state.lines_by_path.get(p)) is None:
            if len(nd := dict.fromkeys(cur_lines, 0)) != len(cur_lines):
                return None
            add_l, rem_d, new_opt = cur_lines, dict[bytes, int](), nd
        elif (diff := _diff_bytes(cur_lines, prev_d, 9, 10)) is None:
            return None
        else:
            add_l, rem_d, new_opt = diff[0], diff[1], None
        per_path[p] = (add_l, rem_d, new_opt)
        all_add.update(add_l)
        all_rem.update(rem_d)
    dropped = [p for p in state.lines_by_path if p not in set(all_paths)]
    for p in dropped:
        all_rem.update(state.lines_by_path[p])
    if len(state.lines_by_path) > 1 or len(all_paths) > 1:
        raw_add = all_add
        if all_add:
            prev_dicts = tuple(state.lines_by_path.values())
            all_add = {ln for ln in all_add if all(ln not in d for d in prev_dicts)}
        if all_rem:
            all_rem -= raw_add
            for p in unchanged:
                all_rem = {ln for ln in all_rem if ln not in state.lines_by_path[p]}
            for p, (_, rem_d, nd) in per_path.items():
                if not all_rem:
                    break
                if nd is not None:
                    all_rem = {ln for ln in all_rem if ln not in nd}
                else:
                    pd = state.lines_by_path[p]
                    all_rem = {ln for ln in all_rem if ln not in pd or ln in rem_d}
    elif moved := (all_add & all_rem):
        all_add -= moved
        all_rem -= moved
    if (delta := _apply_decoded_delta(state, all_add, all_rem, cur_oids, len(all_paths))) is None:
        return None
    for p in dropped:
        del state.lines_by_path[p]
    for p, (add_l, rem_d, nd) in per_path.items():
        if nd is not None:
            state.lines_by_path[p] = nd
        else:
            ld = state.lines_by_path[p]
            for ln in rem_d:
                del ld[ln]
            if add_l:
                ld.update(dict.fromkeys(add_l, 0))
    if (
        len(all_paths) == 1
        and len(state.lines_by_path) == 1
        and (sp := all_paths[0]) in blobs
        and (entry := _try_build_chunk_entry(blobs[sp], locale)) is not None
    ):
        state.chunks_by_path[sp] = entry
        state.lines_by_path.clear()
    return True, delta[0], delta[1]


def extract_textmap_delta(
    reader: FileReader, locale: Locale, *, version_label: str, state: TextMapDeltaState
) -> tuple[bool, set[str], dict[str, str]]:
    primary, medium = _list_textmap_paths(reader, locale)
    all_paths = [*primary, *medium]
    if not all_paths:
        had, removed = (
            state.all_keys is not None,
            state.all_keys if state.all_keys is not None else set[str](),
        )
        state.reset(set(), {}, {})
        return had, removed, {}
    git_rd = reader if isinstance(reader, GitSnapshotReader) else None
    cur_oids = {p: o for p in all_paths if (o := git_rd.blob_oid(p)) is not None} if git_rd else {}
    if (
        state.all_keys is not None
        and len(cur_oids) == len(all_paths)
        and cur_oids == state.oid_by_path
    ):
        return True, set(), {}
    blobs: dict[str, bytes] = {}
    if state.has_lines and state.all_keys is not None:
        if (
            len(all_paths) == 1
            and len(state.chunks_by_path) == 1
            and not state.lines_by_path
            and (sp := all_paths[0]) in state.chunks_by_path
        ):
            blobs[sp] = read_bytes_batch(reader, [sp])[0]
            if (res := _try_chunk_delta(state, sp, blobs[sp], cur_oids)) is not None:
                return res
        if (state.lines_by_path or state.chunks_by_path) and (
            res := _try_line_delta(state, locale, reader, all_paths, cur_oids, blobs)
        ) is not None:
            return res
    if missing := [p for p in all_paths if p not in blobs]:
        blobs.update(zip(missing, read_bytes_batch(reader, missing), strict=True))
    raw_dict = _merge_textmap_blobs(primary, medium, blobs, locale, version_label)
    if state.all_keys is not None:
        if state.prev_raw is not None:
            prev_raw = state.prev_raw
        else:
            dicts = [
                *state.lines_by_path.values(),
                *(_expand_chunks(e) for e in state.chunks_by_path.values()),
            ]
            lines: Sequence[bytes] | set[bytes] = (
                list(dicts[0]) if len(dicts) == 1 else set[bytes]().union(*dicts) if dicts else ()
            )
            prev_raw = dec if (dec := _decode_json_lines(lines)) is not None else {}
        pget = prev_raw.get
        changed = {k: v for k, v in raw_dict.items() if pget(k) != v}
        n_new = sum(1 for k in changed if k not in prev_raw)
        removed_keys: set[str] = (
            prev_raw.keys() - raw_dict.keys()
            if len(prev_raw) - len(raw_dict) + n_new > 0
            else set()
        )
        out = (True, removed_keys, changed)
    else:
        out = (False, set[str](), raw_dict)
    _seed_delta_state(state, locale, all_paths, blobs, raw_dict, cur_oids)
    return out


def parse_supplementary_readable_key(filename: str, locale: Locale) -> str | None:
    if not filename.lower().endswith(".txt") or not (
        matches := _BRACKETED_ID_RE.findall(filename[:-4])
    ):
        return None
    return (
        _strip_locale_suffix(
            _DUPLICATE_NUMBER_RE.sub("", matches[-1].strip()).strip(), locale
        ).strip()
        or None
    )


def strip_anime_book_header(text: str) -> str:
    return _ANIME_HEADER_RE.sub("", text.removeprefix("\ufeff"), count=1)


def _extract_readable(
    reader: FileReader, locale: Locale, vlabel: str, cache: dict[str, str] | None, is_supp: bool
) -> dict[str, str]:
    prefixes = (f"{locale}/", f"Readable/{locale}/") if is_supp else (f"Readable/{locale}/",)
    entries: list[tuple[str, str]] = []
    for p in sorted(reader.list_files() if is_supp else reader.list_files(f"Readable/{locale}")):
        if not p.startswith(prefixes) or not p.lower().endswith(".txt"):
            continue
        fname = p.rsplit("/", 1)[-1]
        if is_supp:
            if (tk := parse_supplementary_readable_key(fname, locale)) is None:
                logger.warning(
                    "[%s] Skipping supplementary Readable without bracketed ID: %s", vlabel, p
                )
                continue
        elif not (tk := _strip_locale_suffix(fname[:-4], locale)):
            continue
        entries.append((tk, p))

    def _dec(raw: bytes, p: str) -> str:
        t = _decode_text(raw, context=p, locale=locale, version_label=vlabel)
        return strip_anime_book_header(t) if is_supp else t

    contents = _decode_cached(reader, [p for _, p in entries], cache, _dec)
    by_key: dict[str, list[tuple[str, str]]] = {}
    for (tk, p), content in zip(entries, contents, strict=True):
        by_key.setdefault(tk, []).append((p, content))
    label = "Supplementary" if is_supp else "Official"
    out: dict[str, str] = {}
    for tk, cands in by_key.items():
        if len(cands) == 1:
            out[tk] = cands[0][1]
        else:
            cp, ct, amb = _best_candidate(cands, locale)
            (logger.warning if amb else logger.debug)(
                "[%s] %s Readable collision for (%s, %s) among %s; selected %s",
                vlabel,
                label,
                locale,
                tk,
                [p for p, _ in cands],
                cp,
            )
            out[tk] = ct
    return out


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
    return "\n".join(ln for ev in subs for ln in ev.plaintext.splitlines() if ln.strip())


def extract_subtitle(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    blob_cache: dict[str, str] | None = None,
) -> dict[str, str]:
    prefix = f"Subtitle/{locale}/"
    by_stem: dict[str, tuple[int, str]] = {}
    for p in sorted(reader.list_files(f"Subtitle/{locale}")):
        if not p.startswith(prefix):
            continue
        name = p.rsplit("/", 1)[-1]
        low = name.lower()
        prio = 0 if low.endswith(".srt") else 1 if low.endswith(".txt") else -1
        if prio >= 0 and ((cur := by_stem.get(stem := name[:-4])) is None or prio < cur[0]):
            by_stem[stem] = (prio, p)
    by_key: dict[str, tuple[int, str]] = {}
    for stem, cand in sorted(by_stem.items()):
        if not (tk := _strip_locale_suffix(stem, locale)):
            continue
        if (ex := by_key.get(tk)) is None:
            by_key[tk] = cand
        else:
            win, lose = (cand, ex) if cand < ex else (ex, cand)
            by_key[tk] = win
            logger.warning(
                "[%s] Subtitle key collision for (%s, %s): preferring %s over %s",
                version_label,
                locale,
                tk,
                win[1],
                lose[1],
            )
    items = sorted(by_key.items())
    contents = _decode_cached(
        reader,
        [p for _, (_, p) in items],
        blob_cache,
        lambda raw, p: parse_subtitle_srt(
            raw, context=p, locale=locale, version_label=version_label
        ),
    )
    return {tk: content for (tk, _), content in zip(items, contents, strict=True) if content}
