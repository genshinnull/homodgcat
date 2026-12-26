from __future__ import annotations

import re
from collections.abc import Mapping

from homodgcat.bundle.models import ReadableTitleRow
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.types import LOCALES, Locale, decode_json_rows
from homodgcat.schemas import models as sm
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.text.extractors import FileReader
from homodgcat.text.normalize import normalize_text

_LOCALE_SUFFIX_RE = re.compile(r"_(?:CHS|EN)$", re.IGNORECASE)
_EQUIP_TABLES: tuple[tuple[str, str, str], ...] = (
    (sm.WEAPON_TABLE, "storyId", "weapon"),
    (sm.RELIQUARY_TABLE, "storyId", "reliquary"),
    (sm.AVATAR_COSTUME_TABLE, "itemId", "avatar_costume"),
    (sm.AVATAR_FLYCLOAK_TABLE, "materialId", "avatar_flycloak"),
)
_TITLE_TABLES: tuple[str, ...] = (
    sm.LOCALIZATION_TABLE,
    sm.DOCUMENT_TABLE,
    *(p for p, _, _ in _EQUIP_TABLES),
)


def _load_tables(reader: FileReader, paths: tuple[str, ...]) -> dict[str, list[dict[str, object]]]:
    if isinstance(reader, SnapshotReader):
        present = [p for p in paths if reader.has_file(p)]
        return {
            p: decode_json_rows(raw, context=p)
            for p, raw in zip(present, read_bytes_batch(reader, present), strict=True)
        }
    out: dict[str, list[dict[str, object]]] = {}
    for p in paths:
        try:
            out[p] = decode_json_rows(reader.read_bytes(p), context=p)
        except FileNotFoundError, KeyError:
            out[p] = []
    return out


def _nonzero_int(val: object) -> int | None:
    return val if type(val) is int and val != 0 else None


def extract_manual_textmap_for_snapshot(
    reader: FileReader,
    field_mapping: sm.FieldMapping,
    raw_textmaps: Mapping[Locale, Mapping[str, str]],
) -> dict[Locale, dict[str, str]]:
    res: dict[Locale, dict[str, str]] = {"CHS": {}, "EN": {}}
    if not (rows := _load_tables(reader, (sm.MANUAL_TEXTMAP_TABLE,)).get(sm.MANUAL_TEXTMAP_TABLE)):
        return res
    id_k = field_mapping.raw_key(sm.MANUAL_TEXTMAP_TABLE, "textMapId")
    h_k = field_mapping.raw_key(sm.MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash")
    for row in rows:
        if isinstance(mid := row.get(id_k), str) and mid and (hv := _nonzero_int(row.get(h_k))):
            hs = str(hv)
            for loc in LOCALES:
                if val := raw_textmaps.get(loc, {}).get(hs):
                    res[loc][mid] = val
    return res


def merge_manual_textmaps(
    rel_map: Mapping[Locale, Mapping[str, str]], beta_map: Mapping[Locale, Mapping[str, str]] | None
) -> dict[Locale, dict[str, str]]:
    b = beta_map or {}
    return {loc: {**b.get(loc, {}), **rel_map.get(loc, {})} for loc in LOCALES}


def _norm_loc_path(asset_path: object, *, is_subtitle: bool) -> str | None:
    if not isinstance(asset_path, str):
        return None
    norm = asset_path.replace("\\", "/").strip()
    low = norm.lower()
    if is_subtitle:
        if not low.endswith(".mihoyobin"):
            return None
        stem = norm.rsplit("/", 1)[-1][:-10]
    elif "readable/" not in low:
        return None
    else:
        base = norm.rsplit("/", 1)[-1]
        stem = base[:-4] if base.lower().endswith(".txt") else base
    return _LOCALE_SUFFIX_RE.sub("", stem).strip() or None


def _extract_loc_path_map(
    loc_rows: list[dict[str, object]], fmap: sm.FieldMapping, *, is_subtitle: bool
) -> dict[int, str]:
    id_k, sc_k, en_k = (fmap.raw_key(sm.LOCALIZATION_TABLE, f) for f in ("id", "scPath", "enPath"))
    return {
        lid: key
        for row in loc_rows
        if (lid := _nonzero_int(row.get(id_k)))
        and (
            key := _norm_loc_path(row.get(sc_k), is_subtitle=is_subtitle)
            or _norm_loc_path(row.get(en_k), is_subtitle=is_subtitle)
        )
    }


def extract_localization_subtitle_map(
    reader: FileReader, field_mapping: sm.FieldMapping
) -> dict[int, str]:
    rows = _load_tables(reader, (sm.LOCALIZATION_TABLE,)).get(sm.LOCALIZATION_TABLE)
    return _extract_loc_path_map(rows, field_mapping, is_subtitle=True) if rows else {}


def _equip_story_titles(
    tables: Mapping[str, list[dict[str, object]]], fmap: sm.FieldMapping
) -> dict[int, tuple[str, int]]:
    out: dict[int, tuple[str, int]] = {}
    for tpath, lfield, kind in _EQUIP_TABLES:
        if rows := tables.get(tpath):
            lk, nk = fmap.raw_key(tpath, lfield), fmap.raw_key(tpath, "nameTextMapHash")
            for row in rows:
                if (did := _nonzero_int(row.get(lk))) and (nh := _nonzero_int(row.get(nk))):
                    out.setdefault(did, (kind, nh))
    return out


def collect_readable_title_hash_keys(
    reader: FileReader, field_mapping: sm.FieldMapping
) -> set[str]:
    tables = _load_tables(reader, _TITLE_TABLES)
    if not tables.get(sm.LOCALIZATION_TABLE) or not (doc_rows := tables.get(sm.DOCUMENT_TABLE)):
        return set()
    tk = field_mapping.raw_key(sm.DOCUMENT_TABLE, "titleTextMapHash")
    return {str(h) for _, h in _equip_story_titles(tables, field_mapping).values()} | {
        str(h) for r in doc_rows if (h := _nonzero_int(r.get(tk)))
    }


def extract_readable_titles_for_snapshot(
    reader: FileReader,
    field_mapping: sm.FieldMapping,
    raw_textmaps: Mapping[Locale, Mapping[str, str]],
    *,
    manual_textmaps: Mapping[Locale, Mapping[str, str]] | None = None,
    substitutions: SubstitutionTable | None = None,
) -> dict[tuple[str, Locale], tuple[str, str]]:
    tables = _load_tables(reader, _TITLE_TABLES)
    loc_rows, doc_rows = tables.get(sm.LOCALIZATION_TABLE), tables.get(sm.DOCUMENT_TABLE)
    if not loc_rows or not doc_rows:
        return {}
    if not (readable_by_loc := _extract_loc_path_map(loc_rows, field_mapping, is_subtitle=False)):
        return {}
    equip_titles = _equip_story_titles(tables, field_mapping)
    did_k, cid_k, th_k = (
        field_mapping.raw_key(sm.DOCUMENT_TABLE, f)
        for f in ("id", "contentLocalizedIds", "titleTextMapHash")
    )
    best: dict[tuple[str, Locale], tuple[tuple[bool, bool, int], str, str]] = {}
    for row in doc_rows:
        if not (did := _nonzero_int(row.get(did_k))):
            continue
        raw_ids = row.get(cid_k)
        lids = (
            [v for v in raw_ids if type(v) is int and v != 0] if isinstance(raw_ids, list) else []
        )
        if not (resolved := [readable_by_loc[i] for i in lids if i in readable_by_loc]):
            continue
        ukeys = list(dict.fromkeys(resolved))
        is_excl = len(resolved) == len(lids) and len(ukeys) == 1
        srcs = [
            *([(True, eq[0], eq[1])] if (eq := equip_titles.get(did)) else []),
            *([(False, "document", th)] if (th := _nonzero_int(row.get(th_k))) else []),
        ]
        if not srcs:
            continue
        for loc in LOCALES:
            ltm = raw_textmaps.get(loc, {})
            lman = manual_textmaps.get(loc) if manual_textmaps else None
            for is_eq, kind, hv in srcs:
                if (raw_t := ltm.get(str(hv))) and (
                    norm := normalize_text(
                        raw_t, locale=loc, manual_textmap=lman, substitutions=substitutions
                    )
                ):
                    rank = (is_excl, is_eq, -did)
                    for tk in ukeys:
                        if (ex := best.get(pair := (tk, loc))) is None or rank > ex[0]:
                            best[pair] = (rank, norm.text, kind)
                    break
    return {pair: (title, kind) for pair, (_, title, kind) in best.items()}


def merge_readable_titles(
    rel_titles: Mapping[tuple[str, Locale], tuple[str, str]],
    beta_titles: Mapping[tuple[str, Locale], tuple[str, str]] | None,
) -> list[ReadableTitleRow]:
    bmap = beta_titles or {}
    return [
        ReadableTitleRow(
            text_key=tk,
            locale=loc,
            title_rel=re_[0] if re_ else None,
            title_beta=be_[0] if be_ else None,
            source_kind=chosen[1] if (chosen := re_ or be_) else "",
            in_rel=re_ is not None,
            in_beta=be_ is not None,
        )
        for tk, loc in sorted(rel_titles.keys() | bmap.keys())
        for re_, be_ in ((rel_titles.get((tk, loc)), bmap.get((tk, loc))),)
    ]
