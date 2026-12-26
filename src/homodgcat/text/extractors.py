from __future__ import annotations

import codecs
import logging
import re
from collections.abc import Callable, Sequence
from itertools import filterfalse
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


def _extract_textmap_entry_lines(blob: bytes, nl: bytes, indent: bytes) -> list[bytes] | None:
    raw = blob.removeprefix(UTF8_BOM_BYTES).rstrip(b" \t\r\n")
    sep = nl + indent
    prefix = b"{" + sep
    suffix = nl + b"}"
    if not raw.startswith(prefix) or not raw.endswith(suffix):
        return None
    body = raw[len(prefix) : -len(suffix)]
    if not body:
        return None
    lines = body.split(sep)
    if not lines[-1].endswith(b","):
        lines[-1] = lines[-1] + b","
    return lines


def _decode_json_lines(lines: Sequence[bytes] | set[bytes]) -> dict[str, str] | None:
    if not lines:
        return {}
    try:
        return _TEXTMAP_STR_DECODER.decode(b"{" + b"".join(lines)[:-1] + b"}")
    except msgspec.DecodeError, msgspec.ValidationError:
        return None


class TextMapDeltaState:
    __slots__ = ("all_keys", "has_lines", "lines_by_path", "oid_by_path", "prev_raw")

    def __init__(self) -> None:
        self.has_lines: bool = False
        self.lines_by_path: dict[str, set[bytes]] = {}
        self.oid_by_path: dict[str, str] = {}
        self.all_keys: set[str] | None = None
        self.prev_raw: dict[str, str] | None = None


def _seed_delta_state(
    state: TextMapDeltaState,
    all_paths: Sequence[str],
    blobs_by_path: dict[str, bytes],
    raw_dict: dict[str, str],
    cur_oids: dict[str, str],
) -> None:
    state.all_keys = set(raw_dict)
    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
    per_path: dict[str, set[bytes]] = {}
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
        line_set = set(lines)
        if len(line_set) != len(lines):
            ok = False
            break
        per_path[path] = line_set
        total_lines += len(line_set)
    if ok:
        if total_lines == len(raw_dict):
            union_ok = True
        elif total_lines > len(raw_dict) and len(per_path) > 1:
            union_ok = len(set[bytes]().union(*per_path.values())) == len(raw_dict)
        else:
            union_ok = False
        if union_ok:
            state.has_lines = True
            state.lines_by_path = per_path
            state.prev_raw = None
            return
    state.has_lines = False
    state.lines_by_path = {}
    state.prev_raw = raw_dict


def _reconstruct_prev_raw(state: TextMapDeltaState) -> dict[str, str]:
    if state.prev_raw is not None:
        return state.prev_raw
    sets = list(state.lines_by_path.values())
    if not sets:
        return {}
    unique_lines = sets[0] if len(sets) == 1 else set[bytes]().union(*sets)
    decoded = _decode_json_lines(unique_lines)
    return decoded if decoded is not None else {}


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
    if state.has_lines and state.all_keys is not None and state.lines_by_path:
        unchanged_paths = {
            p
            for p in all_paths
            if p in state.lines_by_path
            and (oid := cur_oids.get(p)) is not None
            and oid == state.oid_by_path.get(p)
        }
        paths_to_read = [p for p in all_paths if p not in unchanged_paths]
        if paths_to_read:
            blobs_by_path = dict(
                zip(paths_to_read, read_bytes_batch(reader, paths_to_read), strict=True)
            )
        per_path_updates: dict[str, tuple[list[bytes], set[bytes], set[bytes] | None]] = {}
        all_add_set: set[bytes] = set()
        all_rem_set: set[bytes] = set()
        ok = True
        for path in paths_to_read:
            blob = blobs_by_path[path]
            if (fmt := _detect_textmap_line_format(blob)) is None:
                ok = False
                break
            nl, indent = fmt
            cur_lines = _extract_textmap_entry_lines(blob, nl, indent)
            if cur_lines is None:
                ok = False
                break
            prev_set = state.lines_by_path.get(path)
            if prev_set is None:
                new_set = set(cur_lines)
                if len(new_set) != len(cur_lines):
                    ok = False
                    break
                add_l = cur_lines
                rem_s: set[bytes] = set()
                per_path_updates[path] = (add_l, rem_s, new_set)
            else:
                add_l = list(filterfalse(prev_set.__contains__, cur_lines))
                if len(add_l) > len(cur_lines) // 2:
                    ok = False
                    break
                rem_s = prev_set.copy()
                rem_s.difference_update(cur_lines)
                if len(cur_lines) - len(add_l) != len(prev_set) - len(rem_s):
                    ok = False
                    break
                if len(add_l) > 1 and len(set(add_l)) != len(add_l):
                    ok = False
                    break
                per_path_updates[path] = (add_l, rem_s, None)
            all_add_set.update(add_l)
            all_rem_set.update(rem_s)
        if ok:
            cur_path_set = set(all_paths)
            dropped_paths = [p for p in state.lines_by_path if p not in cur_path_set]
            for path in dropped_paths:
                all_rem_set.update(state.lines_by_path[path])
            if len(state.lines_by_path) > 1 or len(all_paths) > 1:
                raw_add_set = all_add_set
                prev_sets = tuple(state.lines_by_path.values())
                if raw_add_set:
                    all_add_set = {ln for ln in raw_add_set if not any(ln in s for s in prev_sets)}
                if all_rem_set:
                    surviving_checks: list[tuple[set[bytes], set[bytes] | None]] = [
                        (state.lines_by_path[p], None) for p in unchanged_paths
                    ]
                    for path, (_, rem_s, new_set) in per_path_updates.items():
                        if new_set is not None:
                            surviving_checks.append((new_set, None))
                        else:
                            surviving_checks.append((state.lines_by_path[path], rem_s))
                    all_rem_set = {
                        ln
                        for ln in all_rem_set
                        if ln not in raw_add_set
                        and not any(
                            (ln in s and (rem is None or ln not in rem))
                            for s, rem in surviving_checks
                        )
                    }
            elif moved := (all_add_set & all_rem_set):
                all_add_set -= moved
                all_rem_set -= moved
            if all(ln and ln[0] == 34 and ln[-1] == 44 for ln in all_add_set):
                add_d = _decode_json_lines(all_add_set)
                rem_d = _decode_json_lines(all_rem_set)
                if (
                    add_d is not None
                    and rem_d is not None
                    and len(add_d) == len(all_add_set)
                    and len(rem_d) == len(all_rem_set)
                    and (
                        add_d.keys().isdisjoint(state.all_keys)
                        if not rem_d
                        else (add_d.keys() - rem_d.keys()).isdisjoint(state.all_keys)
                    )
                ):
                    removed_keys = rem_d.keys() - add_d.keys()
                    rem_get = rem_d.get
                    changed_raw = {k: v for k, v in add_d.items() if rem_get(k) != v}
                    for path in dropped_paths:
                        del state.lines_by_path[path]
                    for path, (add_l, rem_s, new_set) in per_path_updates.items():
                        if new_set is not None:
                            state.lines_by_path[path] = new_set
                        else:
                            line_set = state.lines_by_path[path]
                            if rem_s:
                                line_set -= rem_s
                            if add_l:
                                line_set.update(add_l)
                    if removed_keys:
                        state.all_keys -= removed_keys
                    if add_d:
                        state.all_keys.update(add_d)
                    state.oid_by_path = cur_oids if len(cur_oids) == len(all_paths) else {}
                    state.prev_raw = None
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
        _seed_delta_state(state, all_paths, blobs_by_path, raw_dict, cur_oids)
        return True, removed_keys, changed_raw
    _seed_delta_state(state, all_paths, blobs_by_path, raw_dict, cur_oids)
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
