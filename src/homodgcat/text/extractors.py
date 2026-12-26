from __future__ import annotations

import codecs
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import compress, repeat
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


class FileReader(Protocol):
    def list_files(self, prefix: str | None = None) -> Sequence[str]: ...
    def read_bytes(self, path: str) -> bytes: ...


def _decode_text(
    raw: bytes, *, context: str, locale: Locale | None = None, version_label: str | None = None
) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        prefix = f"[{version_label}] " if version_label is not None else ""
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


def _decode_cached(
    reader: FileReader,
    paths: Sequence[str],
    cache: dict[str, str] | None,
    decoder: Callable[[bytes, str], str],
) -> list[str]:
    git_rd = reader if cache is not None and isinstance(reader, GitSnapshotReader) else None
    oids = [git_rd.blob_oid(p) if git_rd is not None else None for p in paths]
    out = [cache[o] if cache is not None and o is not None and o in cache else "" for o in oids]
    misses = [i for i, o in enumerate(oids) if cache is None or o is None or o not in cache]
    if misses:
        for i, raw in zip(
            misses, read_bytes_batch(reader, [paths[i] for i in misses]), strict=True
        ):
            out[i] = text = decoder(raw, paths[i])
            if cache is not None and (oid := oids[i]) is not None:
                cache[oid] = text
    return out


@dataclass(slots=True)
class TextMapDeltaState:
    prev_raw: dict[str, str] | None = None
    oid_by_path: dict[str, str] = field(default_factory=dict)
    lines_by_path: dict[str, dict[bytes, int]] = field(default_factory=dict)
    all_keys: set[str] | None = None


def _blob_entry_lines(blob: bytes) -> list[bytes] | None:
    raw = blob.removeprefix(UTF8_BOM_BYTES).rstrip(b" \t\r\n")
    nl = b"\r\n" if raw.startswith(b"{\r\n") else b"\n" if raw.startswith(b"{\n") else b""
    if not nl or (end_nl := raw.find(nl, s := 1 + len(nl))) == -1:
        return None
    first = raw[s:end_nl]
    if (q := first.find(b'"')) <= 0 or first[:q].strip(b" \t"):
        return None
    indent = first[:q]
    if not raw.startswith(b"{" + nl + indent) or not raw.endswith(nl + b"}"):
        return None
    parts = raw[: -len(nl) - 1].split(nl + indent)
    if len(parts) < 2:
        return None
    last = parts.pop()
    parts[0] = last if last.endswith(b",") else last + b","
    return parts


def _decode_json_lines(lines: set[bytes]) -> dict[str, str] | None:
    if not lines:
        return {}
    try:
        return _TEXTMAP_STR_DECODER.decode(b"{" + b"".join(lines)[:-1] + b"}")
    except msgspec.DecodeError, msgspec.ValidationError:
        return None


def _try_line_delta(
    state: TextMapDeltaState,
    reader: FileReader,
    all_paths: Sequence[str],
    cur_oids: dict[str, str],
    blobs: dict[str, bytes],
) -> tuple[bool, set[str], dict[str, str]] | None:
    assert state.all_keys is not None
    if set(all_paths) != state.lines_by_path.keys():
        return None
    unchanged = {p for p in all_paths if (o := cur_oids.get(p)) and o == state.oid_by_path.get(p)}
    if to_read := [p for p in all_paths if p not in unchanged]:
        blobs.update(zip(to_read, read_bytes_batch(reader, to_read), strict=True))
    per_path: dict[str, tuple[list[bytes], dict[bytes, int]]] = {}
    all_add, all_rem = set[bytes](), set[bytes]()
    for p in to_read:
        if (cur_lines := _blob_entry_lines(blobs[p])) is None:
            return None
        pd = state.lines_by_path[p]
        rem_d = pd.copy()
        add_l = list(compress(cur_lines, map(rem_d.pop, cur_lines, repeat(1))))
        if (
            len(add_l) > (len(cur_lines) * 9) // 10
            or (len(add_l) > 1 and len(set(add_l)) != len(add_l))
            or (add_l and not pd.keys().isdisjoint(add_l))
        ):
            return None
        per_path[p] = (add_l, rem_d)
        all_add.update(add_l)
        all_rem.update(rem_d)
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
    if (
        not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in all_add)
        or (add_d := _decode_json_lines(all_add)) is None
        or (rem_d := _decode_json_lines(all_rem)) is None
        or len(add_d) != len(all_add)
        or len(rem_d) != len(all_rem)
        or not (add_d.keys() - rem_d.keys()).isdisjoint(state.all_keys)
    ):
        return None
    removed, rget = rem_d.keys() - add_d.keys(), rem_d.get
    state.all_keys -= removed
    state.all_keys.update(add_d)
    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
    state.prev_raw = None
    for p, (add_l, rem_l) in per_path.items():
        ld = state.lines_by_path[p]
        for ln in rem_l:
            del ld[ln]
        if add_l:
            ld.update(dict.fromkeys(add_l, 0))
    return True, removed, {k: v for k, v in add_d.items() if rget(k) != v}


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
        state.prev_raw, state.oid_by_path, state.lines_by_path, state.all_keys = {}, {}, {}, set()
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
    if (
        state.all_keys is not None
        and state.lines_by_path
        and (delta := _try_line_delta(state, reader, all_paths, cur_oids, blobs)) is not None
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
            raw = blobs[p]
            try:
                dec = _TEXTMAP_STR_DECODER.decode(raw.removeprefix(UTF8_BOM_BYTES))
            except msgspec.ValidationError, msgspec.DecodeError:
                parsed = decode_json_bytes(raw, context=p, version_label=version_label)
                dec = (
                    {
                        k: v
                        for k, v in cast("dict[str, object]", parsed).items()
                        if isinstance(v, str)
                    }
                    if isinstance(parsed, dict)
                    else {}
                )
                if parsed is not None and not isinstance(parsed, dict):
                    logger.warning(
                        "[%s] Expected JSON object in %s, got %s",
                        version_label,
                        p,
                        type(parsed).__name__,
                    )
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
        prev = _decode_json_lines(set[bytes]().union(*state.lines_by_path.values()))
    state.all_keys = set(cur_raw)
    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
    per_path, total = dict[str, dict[bytes, int]](), 0
    for p in all_paths:
        if (
            (lines := _blob_entry_lines(blobs[p])) is None
            or not all(ln and ln[0] == 34 and ln[-1] == 44 for ln in lines)
            or len(ld := dict.fromkeys(lines, 0)) != len(lines)
        ):
            break
        per_path[p], total = ld, total + len(ld)
    ok_seed = len(per_path) == len(all_paths) and (
        total == len(cur_raw) or len(set[bytes]().union(*per_path.values())) == len(cur_raw)
    )
    state.lines_by_path, state.prev_raw = (per_path, None) if ok_seed else ({}, cur_raw)
    if prev is None:
        return False, set(), cur_raw
    pget = prev.get
    changed = {k: v for k, v in cur_raw.items() if pget(k) != v}
    n_new = sum(1 for k in changed if k not in prev)
    removed = prev.keys() - cur_raw.keys() if len(prev) - len(cur_raw) + n_new > 0 else set[str]()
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
        (logger.warning if len(top) > 1 else logger.debug)(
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
            logger.warning(
                "[%s] Subtitle key collision for (%s, %s): preferring %s over %s",
                version_label,
                locale,
                tk,
                by_key[tk][1],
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
