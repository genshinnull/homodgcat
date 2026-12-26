from __future__ import annotations

import codecs
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import compress, pairwise, repeat
from typing import Protocol, cast

import msgspec
import pysubs2

from homodgcat.core.types import LOCALES, UTF8_BOM_BYTES, Locale, decode_json_bytes
from homodgcat.sources.base import read_bytes_batch
from homodgcat.sources.git_reader import GitSnapshotReader

logger = logging.getLogger(__name__)
_TEXTMAP_STR_DECODER = msgspec.json.Decoder(dict[str, str])
_TEXTMAP_PRIMARY_RE = {loc: re.compile(rf"^Text(?:Map)?{loc}(?:_\d+)?\.json$") for loc in LOCALES}
_TEXTMAP_MEDIUM_RE = {
    loc: re.compile(rf"^(?:Text(?:Map)?_Medium_?{loc}|Text(?:Map)?{loc}_Medium)(?:_\d+)?\.json$")
    for loc in LOCALES
}
_LOCALE_SUFFIX_RE = {loc: re.compile(rf"_{loc}$", re.IGNORECASE) for loc in LOCALES}
_BRACKETED_ID_RE = re.compile(r"\[([^\[\]]+)\]")
_DUPLICATE_NUMBER_RE = re.compile(r"\s*\(\d+\)$")
_ANIME_HEADER_RE = re.compile(r"\A<!--\s*LANG:[^\n]*?-->[ \t]*\r?\n?")
_UTF8_MULTIBYTE_RE = re.compile(
    rb"(?:[\xc2-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]{2}"
    rb"|\xed[\x80-\x9f][\x80-\xbf]|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}"
    rb"|\xf4[\x80-\x8f][\x80-\xbf]{2})"
)
_CHUNK_DIFF_MIN_BYTES = 16_000_000
_CHUNK_ANCHOR_BY_LOCALE: dict[Locale, bytes] = {"CHS": b'\xe3\x80\x82",', "EN": b'.",'}
type _ChunkPathEntry = tuple[bytes, bytes, bytes, dict[bytes, int], bytes]


class FileReader(Protocol):
    def list_files(self, prefix: str | None = None) -> Sequence[str]: ...
    def read_bytes(self, path: str) -> bytes: ...


def _decode_text(
    raw: bytes, *, context: str, locale: Locale | None = None, version_label: str | None = None
) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pfx = f"[{version_label}] " if version_label is not None else ""
        fallbacks: list[tuple[str, bool]] = []
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            fallbacks.append(("utf-16", False))
        if not raw.startswith(UTF8_BOM_BYTES):
            fallbacks.append(("gb18030", locale == "EN"))
            if locale != "CHS" and _UTF8_MULTIBYTE_RE.search(raw) is None:
                fallbacks.append(("cp1252", False))
        for enc, reject_cjk in fallbacks:
            try:
                dec = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            bad = any((ord(c) < 0x20 and c not in "\t\n\r") or 0x7F <= ord(c) <= 0x9F for c in dec)
            if not bad and (not reject_cjk or cjk_ratio(dec) == 0.0):
                logger.debug("%sDecoded non-UTF-8 %s using fallback encoding %s", pfx, context, enc)
                return dec.removeprefix("\ufeff")
        logger.warning(
            "%sInvalid UTF-8 bytes in %s; decoding with replacement characters", pfx, context
        )
        return raw.decode("utf-8", errors="replace").removeprefix("\ufeff")


def cjk_ratio(text: str) -> float:
    cps = [ord(c) for c in text if not c.isspace()]
    if not cps:
        return 0.0
    return sum(
        0x4E00 <= p <= 0x9FFF
        or 0x3400 <= p <= 0x4DBF
        or 0xF900 <= p <= 0xFAFF
        or 0x20000 <= p <= 0x2A6DF
        for p in cps
    ) / len(cps)


def _decode_cached(
    reader: FileReader,
    paths: Sequence[str],
    cache: dict[str, str] | None,
    decoder: Callable[[bytes, str], str],
) -> list[str]:
    if cache is None:
        return [decoder(r, p) for p, r in zip(paths, read_bytes_batch(reader, paths), strict=True)]
    oids = [reader.blob_oid(p) if isinstance(reader, GitSnapshotReader) else None for p in paths]
    out = [cache.get(o, "") if o else "" for o in oids]
    if misses := [i for i, o in enumerate(oids) if not o or o not in cache]:
        for i, raw in zip(
            misses, read_bytes_batch(reader, [paths[i] for i in misses]), strict=True
        ):
            out[i] = text = decoder(raw, paths[i])
            if o := oids[i]:
                cache[o] = text
    return out


@dataclass(slots=True)
class TextMapDeltaState:
    prev_raw: dict[str, str] | None = None
    oid_by_path: dict[str, str] = field(default_factory=dict)
    lines_by_path: dict[str, dict[bytes, int]] = field(default_factory=dict)
    chunks_by_path: dict[str, _ChunkPathEntry] = field(default_factory=dict)
    all_keys: set[str] | None = None


def _split_json_blob(
    blob: bytes, anchor: bytes = b"", min_parts: int = 2
) -> tuple[bytes, bytes, int, int, list[bytes], bytes] | None:
    s, e = 3 if blob.startswith(UTF8_BOM_BYTES) else 0, len(blob)
    while e > s and blob[e - 1] in (32, 9, 13, 10):
        e -= 1
    nl = b"\r\n" if blob.startswith(b"{\r\n", s) else b"\n" if blob.startswith(b"{\n", s) else b""
    if not nl or (end_nl := blob.find(nl, pos := s + 1 + len(nl))) == -1:
        return None
    first = blob[pos:end_nl]
    if (q := first.find(b'"')) <= 0 or first[:q].strip(b" \t"):
        return None
    indent = first[:q]
    pre, suf, sep = b"{" + nl + indent, nl + b"}", nl + indent
    bs, be = s + len(pre), e - len(suf)
    if not (blob.startswith(pre, s) and blob.endswith(suf, s, e) and be > bs):
        return None
    parts, trim = blob.split(anchor + sep), len(blob) - be
    if len(parts) < min_parts or len(parts[-1]) <= trim or (anchor and len(parts[0]) < bs):
        return None
    last = parts.pop()[:-trim]
    last = last if last.endswith(b",") else last + b","
    parts[0] = parts[0][bs:] if anchor else last
    return nl, indent, bs, be, parts, last


def _build_chunk_entry(
    blob: bytes, locale: Locale, expected: int | None = None
) -> _ChunkPathEntry | None:
    tok = _CHUNK_ANCHOR_BY_LOCALE[locale]
    if len(blob) < _CHUNK_DIFF_MIN_BYTES or (sp := _split_json_blob(blob, tok, 256)) is None:
        return None
    nl, indent, bs, be, parts, last = sp
    sep = nl + indent
    ks = [
        ln[1:q]
        for ln in blob[bs : bs + 16384].split(sep, 16)[:16]
        if ln.startswith(b'"') and (q := ln.find(b'":', 1, 32)) != -1
    ]
    if len(ks) < 8 or not (
        all(a < b for a, b in pairwise(ks))
        or (all(k.isdigit() for k in ks) and all(int(a) < int(b) for a, b in pairwise(ks)))
    ):
        return None
    if expected is not None and (
        blob[bs] != 34
        or (blob[be - 1] != 34 and blob[be - 2 : be] != b'",')
        or blob.count(b"\n", bs, be) != expected - 1
        or blob.count(b'",' + sep + b'"', bs, be) != expected - 1
    ):
        return None
    cd = dict.fromkeys(parts, 0)
    return (nl, indent, tok, cd, last) if len(cd) == len(parts) else None


def _decode_json_lines(lines: Sequence[bytes] | set[bytes]) -> dict[str, str] | None:
    if not lines:
        return {}
    try:
        return _TEXTMAP_STR_DECODER.decode(b"{" + b"".join(lines)[:-1] + b"}")
    except msgspec.DecodeError, msgspec.ValidationError:
        return None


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


def _apply_delta(
    state: TextMapDeltaState, add_s: set[bytes], rem_s: set[bytes], oids: dict[str, str], n: int
) -> tuple[set[str], dict[str, str]] | None:
    assert state.all_keys is not None
    if (
        not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in add_s)
        or (add_d := _decode_json_lines(add_s)) is None
        or (rem_d := _decode_json_lines(rem_s)) is None
        or len(add_d) != len(add_s)
        or len(rem_d) != len(rem_s)
        or not (add_d.keys() - rem_d.keys()).isdisjoint(state.all_keys)
    ):
        return None
    removed, rget = rem_d.keys() - add_d.keys(), rem_d.get
    state.all_keys -= removed
    state.all_keys.update(add_d)
    state.oid_by_path = oids if len(oids) == n else {}
    state.prev_raw = None
    return removed, {k: v for k, v in add_d.items() if rget(k) != v}


def _try_chunk_delta(
    state: TextMapDeltaState, path: str, blob: bytes, cur_oids: dict[str, str]
) -> tuple[bool, set[str], dict[str, str]] | None:
    nl, indent, tok, prev_cd, prev_last = state.chunks_by_path[path]
    if (
        (sp := _split_json_blob(blob, tok, 256)) is None
        or sp[:2] != (nl, indent)
        or (cdiff := _diff_bytes(sp[4], prev_cd, 2, 5)) is None
    ):
        return None
    add_c, rem_cd = cdiff
    sep, anchor = nl + indent, tok + nl + indent
    add_l, rem_l = ((anchor.join(cs) + tok).split(sep) if cs else [] for cs in (add_c, rem_cd))
    if sp[5] != prev_last:
        add_l.extend(sp[5].split(sep))
        rem_l.extend(prev_last.split(sep))
    if rem_l and add_l:
        rld = dict.fromkeys(rem_l, 0)
        add_l, rem_set = list(compress(add_l, map(rld.pop, add_l, repeat(1)))), set(rld)
    else:
        rem_set = set(rem_l)
    if (
        len(add_set := set(add_l)) != len(add_l)
        or (delta := _apply_delta(state, add_set, rem_set, cur_oids, 1)) is None
    ):
        return None
    for k in rem_cd:
        del prev_cd[k]
    prev_cd.update(dict.fromkeys(add_c, 0))
    state.chunks_by_path[path] = (nl, indent, tok, prev_cd, sp[5])
    return True, delta[0], delta[1]


def _try_line_delta(
    state: TextMapDeltaState,
    locale: Locale,
    reader: FileReader,
    all_paths: Sequence[str],
    cur_oids: dict[str, str],
    blobs: dict[str, bytes],
) -> tuple[bool, set[str], dict[str, str]] | None:
    for p, (nl, ind, tok, cd, last) in state.chunks_by_path.items():
        sep = nl + ind
        lines = ((tok + sep).join(cd) + tok).split(sep) if cd else []
        state.lines_by_path[p] = dict.fromkeys((*lines, *last.split(sep)), 0)
    state.chunks_by_path.clear()
    if set(all_paths) != state.lines_by_path.keys():
        return None
    unchanged = {p for p in all_paths if (o := cur_oids.get(p)) and o == state.oid_by_path.get(p)}
    if to_read := [p for p in all_paths if p not in unchanged and p not in blobs]:
        blobs.update(zip(to_read, read_bytes_batch(reader, to_read), strict=True))
    per_path: dict[str, tuple[list[bytes], dict[bytes, int]]] = {}
    all_add, all_rem = set[bytes](), set[bytes]()
    for p in (p for p in all_paths if p not in unchanged):
        if (sp := _split_json_blob(blobs[p])) is None or (
            diff := _diff_bytes(sp[4], state.lines_by_path[p], 9, 10)
        ) is None:
            return None
        per_path[p] = diff
        all_add.update(diff[0])
        all_rem.update(diff[1])
    if len(all_paths) > 1:
        raw_add, pds = all_add, tuple(state.lines_by_path.values())
        all_add = {ln for ln in all_add if all(ln not in d for d in pds)}
        all_rem = {
            ln
            for ln in all_rem - raw_add
            if all(
                ln not in state.lines_by_path[p] or (p in per_path and ln in per_path[p][1])
                for p in all_paths
            )
        }
    if (delta := _apply_delta(state, all_add, all_rem, cur_oids, len(all_paths))) is None:
        return None
    for p, (add_l, rem_l) in per_path.items():
        ld = state.lines_by_path[p]
        for k in rem_l:
            del ld[k]
        ld.update(dict.fromkeys(add_l, 0))
    if (
        len(all_paths) == 1
        and (sp_p := all_paths[0]) in blobs
        and (entry := _build_chunk_entry(blobs[sp_p], locale))
    ):
        state.chunks_by_path[sp_p] = entry
        state.lines_by_path.clear()
    return True, delta[0], delta[1]


def extract_textmap_delta(
    reader: FileReader, locale: Locale, *, version_label: str, state: TextMapDeltaState
) -> tuple[bool, set[str], dict[str, str]]:
    pre, mre = _TEXTMAP_PRIMARY_RE[locale], _TEXTMAP_MEDIUM_RE[locale]
    files = [
        (p, p.rsplit("/", 1)[-1])
        for p in sorted(reader.list_files("TextMap"))
        if p.startswith("TextMap/")
    ]
    primary = [p for p, f in files if pre.match(f)]
    medium = [p for p, f in files if not pre.match(f) and mre.match(f)]
    if not (all_paths := [*primary, *medium]):
        had, removed = state.all_keys is not None, set(state.all_keys or ())
        state.prev_raw, state.oid_by_path = {}, {}
        state.lines_by_path, state.chunks_by_path, state.all_keys = {}, {}, set()
        return had, removed, {}
    git_rd = reader if isinstance(reader, GitSnapshotReader) else None
    cur_oids = {p: o for p in all_paths if (o := git_rd.blob_oid(p)) is not None} if git_rd else {}
    same_oids = len(cur_oids) == len(all_paths) and cur_oids == state.oid_by_path
    if state.all_keys is not None and same_oids:
        return True, set(), {}
    blobs: dict[str, bytes] = {}
    if state.all_keys is not None:
        if len(all_paths) == 1 and (sp := all_paths[0]) in state.chunks_by_path:
            blobs[sp] = read_bytes_batch(reader, [sp])[0]
            if (delta := _try_chunk_delta(state, sp, blobs[sp], cur_oids)) is not None:
                return delta
        if (state.chunks_by_path or state.lines_by_path) and (
            delta := _try_line_delta(state, locale, reader, all_paths, cur_oids, blobs)
        ):
            return delta
    if to_read := [p for p in all_paths if p not in blobs]:
        blobs.update(zip(to_read, read_bytes_batch(reader, to_read), strict=True))
    cur_raw: dict[str, str] = {}
    for paths, fmt in (
        (primary, "[%s] Duplicate primary TextMap key %s (%s) differs in %s; keeping earlier"),
        (medium, "[%s] TextMap key %s (%s) differs in medium file %s; keeping primary"),
    ):
        for p in paths:
            try:
                dec = _TEXTMAP_STR_DECODER.decode(blobs[p].removeprefix(UTF8_BOM_BYTES))
            except msgspec.ValidationError, msgspec.DecodeError:
                parsed = decode_json_bytes(blobs[p], context=p, version_label=version_label)
                if not isinstance(parsed, dict):
                    if parsed is not None:
                        msg = "[%s] Expected JSON object in %s, got %s"
                        logger.warning(msg, version_label, p, type(parsed).__name__)
                    continue
                dec = {
                    k: v for k, v in cast("dict[str, object]", parsed).items() if isinstance(v, str)
                }
            if not cur_raw:
                cur_raw = dec
            elif dec.keys().isdisjoint(cur_raw):
                cur_raw, other = (dec, cur_raw) if len(dec) > len(cur_raw) else (cur_raw, dec)
                cur_raw.update(other)
            else:
                for k, v in dec.items():
                    if k not in cur_raw:
                        cur_raw[k] = v
                    elif cur_raw[k] != v:
                        logger.warning(fmt, version_label, k, locale, p)
    prev = state.prev_raw
    if prev is None and state.all_keys is not None and state.lines_by_path:
        ds = list(state.lines_by_path.values())
        prev = _decode_json_lines(list(ds[0]) if len(ds) == 1 else set[bytes]().union(*ds))
    state.all_keys = set(cur_raw)
    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
    state.lines_by_path, state.chunks_by_path, state.prev_raw = {}, {}, None
    if len(all_paths) == 1 and (
        entry := _build_chunk_entry(blobs[all_paths[0]], locale, len(cur_raw))
    ):
        state.chunks_by_path = {all_paths[0]: entry}
    else:
        per_path, total = dict[str, dict[bytes, int]](), 0
        for p in all_paths:
            if (
                (sp := _split_json_blob(blobs[p])) is None
                or not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in sp[4])
                or len(ld := dict.fromkeys(sp[4], 0)) != len(sp[4])
            ):
                break
            per_path[p], total = ld, total + len(ld)
        if len(per_path) == len(all_paths) and (
            total == len(cur_raw) or len(set[bytes]().union(*per_path.values())) == len(cur_raw)
        ):
            state.lines_by_path = per_path
        else:
            state.prev_raw = cur_raw
    if prev is None:
        return False, set(), cur_raw
    pget = prev.get
    changed = {k: v for k, v in cur_raw.items() if pget(k) != v}
    removed = prev.keys() - cur_raw.keys() if len(prev) != len(cur_raw) or changed else set[str]()
    return True, removed, changed


def extract_textmap(reader: FileReader, locale: Locale, *, version_label: str) -> dict[str, str]:
    return extract_textmap_delta(
        reader, locale, version_label=version_label, state=TextMapDeltaState()
    )[2]


def parse_supplementary_readable_key(filename: str, locale: Locale) -> str | None:
    if not filename.lower().endswith(".txt") or not (
        matches := _BRACKETED_ID_RE.findall(filename[:-4])
    ):
        return None
    stem = _DUPLICATE_NUMBER_RE.sub("", matches[-1].strip()).strip()
    return _LOCALE_SUFFIX_RE[locale].sub("", stem).strip() or None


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
        elif not (tk := _LOCALE_SUFFIX_RE[locale].sub("", fname[:-4])):
            continue
        entries.append((tk, p))

    def _dec(raw: bytes, p: str) -> str:
        t = _decode_text(raw, context=p, locale=locale, version_label=vlabel)
        return strip_anime_book_header(t) if is_supp else t

    by_key: dict[str, list[tuple[str, str]]] = {}
    for (tk, p), content in zip(
        entries, _decode_cached(reader, [p for _, p in entries], cache, _dec), strict=True
    ):
        by_key.setdefault(tk, []).append((p, content))
    label, out = "Supplementary" if is_supp else "Official", dict[str, str]()
    for tk, cands in by_key.items():
        if len(cands) == 1:
            out[tk] = cands[0][1]
            continue
        scored = [
            (
                2 if not t.strip() else int((r != 0.0) if locale == "EN" else (r <= 0.0)),
                r if locale == "EN" else -r,
                p,
                t,
            )
            for p, t in cands
            for r in (cjk_ratio(t),)
        ]
        btier, _, cp, ct = min(scored, key=lambda e: (e[0], e[1], e[2]))
        top = {
            e[3].replace("\r\n", "\n").replace("\r", "\n").strip() for e in scored if e[0] == btier
        }
        msg = "[%s] %s Readable collision for (%s, %s) among %s; selected %s"
        (logger.warning if len(top) > 1 else logger.debug)(
            msg, vlabel, label, locale, tk, [p for p, _ in cands], cp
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
        pfx = f"[{version_label}] " if version_label is not None else ""
        logger.warning("%sFailed to parse subtitle %s via pysubs2: %s", pfx, context, exc)
        return ""
    return "\n".join(ln for ev in subs for ln in ev.plaintext.splitlines() if ln.strip())


def extract_subtitle(
    reader: FileReader,
    locale: Locale,
    *,
    version_label: str,
    blob_cache: dict[str, str] | None = None,
) -> dict[str, str]:
    prefix, by_stem = f"Subtitle/{locale}/", dict[str, tuple[int, str]]()
    for p in sorted(reader.list_files(f"Subtitle/{locale}")):
        if p.startswith(prefix):
            low = (name := p.rsplit("/", 1)[-1]).lower()
            prio = 0 if low.endswith(".srt") else 1 if low.endswith(".txt") else -1
            if prio >= 0 and ((cur := by_stem.get(stem := name[:-4])) is None or prio < cur[0]):
                by_stem[stem] = (prio, p)
    by_key: dict[str, tuple[int, str]] = {}
    for stem, cand in sorted(by_stem.items()):
        if not (tk := _LOCALE_SUFFIX_RE[locale].sub("", stem)):
            continue
        if (ex := by_key.get(tk)) is None:
            by_key[tk] = cand
        else:
            by_key[tk], lose = (cand, ex) if cand < ex else (ex, cand)
            msg = "[%s] Subtitle key collision for (%s, %s): preferring %s over %s"
            logger.warning(msg, version_label, locale, tk, by_key[tk][1], lose[1])
    items = sorted(by_key.items())

    contents = _decode_cached(
        reader,
        [p for _, (_, p) in items],
        blob_cache,
        lambda r, p: parse_subtitle_srt(r, context=p, locale=locale, version_label=version_label),
    )
    return {tk: content for (tk, _), content in zip(items, contents, strict=True) if content}
