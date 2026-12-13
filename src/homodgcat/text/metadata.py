from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol

from homodgcat.bundle.models import ReadableTitleRow
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.types import LOCALES, Locale, decode_json_rows
from homodgcat.schemas import models as schema_models
from homodgcat.sources.base import SnapshotReader, read_bytes_batch
from homodgcat.text.extractors import FileReader
from homodgcat.text.normalize import normalize_text

_LOCALE_SUFFIX_RE = re.compile(r"_(?:CHS|EN)$", re.IGNORECASE)
_EQUIP_TABLES: tuple[tuple[str, str, str], ...] = (
    (schema_models.WEAPON_TABLE, "storyId", "weapon"),
    (schema_models.RELIQUARY_TABLE, "storyId", "reliquary"),
    (schema_models.AVATAR_COSTUME_TABLE, "itemId", "avatar_costume"),
    (schema_models.AVATAR_FLYCLOAK_TABLE, "materialId", "avatar_flycloak"),
)
_TITLE_TABLES: tuple[str, ...] = (
    schema_models.LOCALIZATION_TABLE,
    schema_models.DOCUMENT_TABLE,
    *(table_path for table_path, _, _ in _EQUIP_TABLES),
)


class FieldMappingProtocol(Protocol):
    def raw_key(self, source_path: str, canonical_field: str) -> str: ...


def _load_tables(reader: FileReader, paths: tuple[str, ...]) -> dict[str, list[dict[str, object]]]:
    if isinstance(reader, SnapshotReader):
        present = [path for path in paths if reader.has_file(path)]
        return {
            path: decode_json_rows(raw, context=path)
            for path, raw in zip(present, read_bytes_batch(reader, present), strict=True)
        }
    tables: dict[str, list[dict[str, object]]] = {}
    for path in paths:
        try:
            tables[path] = decode_json_rows(reader.read_bytes(path), context=path)
        except FileNotFoundError, KeyError:
            tables[path] = []
    return tables


def _nonzero_int(value: object) -> int | None:
    return value if type(value) is int and value != 0 else None


def extract_manual_textmap_for_snapshot(
    reader: FileReader,
    field_mapping: FieldMappingProtocol,
    raw_textmaps: Mapping[Locale, Mapping[str, str]],
) -> dict[Locale, dict[str, str]]:
    result: dict[Locale, dict[str, str]] = {"CHS": {}, "EN": {}}
    rows = _load_tables(reader, (schema_models.MANUAL_TEXTMAP_TABLE,)).get(
        schema_models.MANUAL_TEXTMAP_TABLE
    )
    if not rows:
        return result
    id_key = field_mapping.raw_key(schema_models.MANUAL_TEXTMAP_TABLE, "textMapId")
    hash_key = field_mapping.raw_key(
        schema_models.MANUAL_TEXTMAP_TABLE, "textMapContentTextMapHash"
    )
    for row in rows:
        if (
            isinstance(manual_id := row.get(id_key), str)
            and manual_id
            and (hash_val := _nonzero_int(row.get(hash_key))) is not None
        ):
            hash_str = str(hash_val)
            for locale in LOCALES:
                if text_value := raw_textmaps.get(locale, {}).get(hash_str):
                    result[locale][manual_id] = text_value
    return result


def merge_manual_textmaps(
    rel_map: Mapping[Locale, Mapping[str, str]],
    beta_map: Mapping[Locale, Mapping[str, str]] | None,
) -> dict[Locale, dict[str, str]]:
    merged: dict[Locale, dict[str, str]] = {
        locale: dict(rel_map.get(locale, {})) for locale in LOCALES
    }
    if beta_map is not None:
        for locale in LOCALES:
            for key, value in beta_map.get(locale, {}).items():
                merged[locale].setdefault(key, value)
    return merged


def normalize_localization_readable_path(asset_path: str) -> str | None:
    normalized = asset_path.replace("\\", "/").strip()
    if "readable/" not in normalized.lower():
        return None
    basename = normalized.rsplit("/", 1)[-1]
    basename = basename[:-4] if basename.lower().endswith(".txt") else basename
    return _LOCALE_SUFFIX_RE.sub("", basename).strip() or None


def normalize_localization_subtitle_path(asset_path: str) -> str | None:
    normalized = asset_path.replace("\\", "/").strip()
    if not normalized.lower().endswith(".mihoyobin"):
        return None
    basename = normalized.rsplit("/", 1)[-1][:-10]
    return _LOCALE_SUFFIX_RE.sub("", basename).strip() or None


def extract_localization_subtitle_map(
    reader: FileReader, field_mapping: FieldMappingProtocol
) -> dict[int, str]:
    loc_rows = _load_tables(reader, (schema_models.LOCALIZATION_TABLE,)).get(
        schema_models.LOCALIZATION_TABLE
    )
    if not loc_rows:
        return {}
    loc_id_key, sc_path_key, en_path_key = (
        field_mapping.raw_key(schema_models.LOCALIZATION_TABLE, field)
        for field in ("id", "scPath", "enPath")
    )
    result: dict[int, str] = {}
    for row in loc_rows:
        if (loc_id := _nonzero_int(row.get(loc_id_key))) is None:
            continue
        sc_path, en_path = row.get(sc_path_key), row.get(en_path_key)
        subtitle_key = (
            normalize_localization_subtitle_path(sc_path) if isinstance(sc_path, str) else None
        ) or (normalize_localization_subtitle_path(en_path) if isinstance(en_path, str) else None)
        if subtitle_key is not None:
            result[loc_id] = subtitle_key
    return result


def _equip_story_titles(
    tables: Mapping[str, list[dict[str, object]]], field_mapping: FieldMappingProtocol
) -> dict[int, tuple[str, int]]:
    story_titles: dict[int, tuple[str, int]] = {}
    for table_path, link_field, source_kind in _EQUIP_TABLES:
        if rows := tables.get(table_path):
            link_key = field_mapping.raw_key(table_path, link_field)
            name_key = field_mapping.raw_key(table_path, "nameTextMapHash")
            for row in rows:
                if (doc_id := _nonzero_int(row.get(link_key))) is not None and (
                    name_hash := _nonzero_int(row.get(name_key))
                ) is not None:
                    story_titles.setdefault(doc_id, (source_kind, name_hash))
    return story_titles


def collect_readable_title_hash_keys(
    reader: FileReader, field_mapping: FieldMappingProtocol
) -> set[str]:
    tables = _load_tables(reader, _TITLE_TABLES)
    if not tables.get(schema_models.LOCALIZATION_TABLE) or not (
        doc_rows := tables.get(schema_models.DOCUMENT_TABLE)
    ):
        return set()
    title_hash_key = field_mapping.raw_key(schema_models.DOCUMENT_TABLE, "titleTextMapHash")
    return {
        str(name_hash) for _, name_hash in _equip_story_titles(tables, field_mapping).values()
    } | {
        str(title_hash)
        for row in doc_rows
        if (title_hash := _nonzero_int(row.get(title_hash_key))) is not None
    }


def extract_readable_titles_for_snapshot(
    reader: FileReader,
    field_mapping: FieldMappingProtocol,
    raw_textmaps: Mapping[Locale, Mapping[str, str]],
    *,
    manual_textmaps: Mapping[Locale, Mapping[str, str]] | None = None,
    substitutions: SubstitutionTable | None = None,
) -> dict[tuple[str, Locale], tuple[str, str]]:
    tables = _load_tables(reader, _TITLE_TABLES)
    loc_rows = tables.get(schema_models.LOCALIZATION_TABLE)
    doc_rows = tables.get(schema_models.DOCUMENT_TABLE)
    if not loc_rows or not doc_rows:
        return {}
    loc_id_key, sc_path_key, en_path_key = (
        field_mapping.raw_key(schema_models.LOCALIZATION_TABLE, field)
        for field in ("id", "scPath", "enPath")
    )
    readable_key_by_loc_id: dict[int, str] = {}
    for row in loc_rows:
        if (loc_id := _nonzero_int(row.get(loc_id_key))) is None:
            continue
        sc_path, en_path = row.get(sc_path_key), row.get(en_path_key)
        readable_key = (
            normalize_localization_readable_path(sc_path) if isinstance(sc_path, str) else None
        ) or (normalize_localization_readable_path(en_path) if isinstance(en_path, str) else None)
        if readable_key is not None:
            readable_key_by_loc_id[loc_id] = readable_key
    if not readable_key_by_loc_id:
        return {}

    equip_titles = _equip_story_titles(tables, field_mapping)
    doc_id_key, content_ids_key, title_hash_key = (
        field_mapping.raw_key(schema_models.DOCUMENT_TABLE, field)
        for field in ("id", "contentLocalizedIds", "titleTextMapHash")
    )
    best_titles: dict[tuple[str, Locale], tuple[tuple[bool, bool, int], str, str]] = {}
    for row in doc_rows:
        if (doc_id := _nonzero_int(row.get(doc_id_key))) is None:
            continue
        raw_content_ids = row.get(content_ids_key)
        loc_ids = (
            [val for val in raw_content_ids if type(val) is int and val != 0]
            if isinstance(raw_content_ids, list)
            else ([single_id] if (single_id := _nonzero_int(raw_content_ids)) is not None else [])
        )
        if not (
            resolved_keys := [
                readable_key_by_loc_id[loc_id]
                for loc_id in loc_ids
                if loc_id in readable_key_by_loc_id
            ]
        ):
            continue
        unique_keys = list(dict.fromkeys(resolved_keys))
        is_exclusive = len(resolved_keys) == len(loc_ids) and len(unique_keys) == 1
        title_sources = [
            *(
                [(True, equip_entry[0], equip_entry[1])]
                if (equip_entry := equip_titles.get(doc_id)) is not None
                else []
            ),
            *(
                [(False, "document", title_hash)]
                if (title_hash := _nonzero_int(row.get(title_hash_key))) is not None
                else []
            ),
        ]
        if not title_sources:
            continue
        for locale in LOCALES:
            locale_textmap = raw_textmaps.get(locale, {})
            locale_manual = manual_textmaps.get(locale) if manual_textmaps else None
            chosen: tuple[bool, str, str] | None = None
            for is_equip, source_kind, hash_val in title_sources:
                if (
                    (raw_title := locale_textmap.get(str(hash_val)))
                    and (
                        normalized := normalize_text(
                            raw_title,
                            locale=locale,
                            manual_textmap=locale_manual,
                            substitutions=substitutions,
                        )
                    )
                    and normalized.text
                ):
                    chosen = (is_equip, source_kind, normalized.text)
                    break
            if chosen is not None:
                rank = (is_exclusive, chosen[0], -doc_id)
                for text_key in unique_keys:
                    if (existing := best_titles.get((text_key, locale))) is None or rank > existing[
                        0
                    ]:
                        best_titles[(text_key, locale)] = (rank, chosen[2], chosen[1])
    return {pair: (title, kind) for pair, (_, title, kind) in best_titles.items()}


def merge_readable_titles(
    rel_titles: Mapping[tuple[str, Locale], tuple[str, str]],
    beta_titles: Mapping[tuple[str, Locale], tuple[str, str]] | None,
) -> list[ReadableTitleRow]:
    beta_map = beta_titles or {}
    return [
        ReadableTitleRow(
            text_key=text_key,
            locale=locale,
            title_rel=rel_entry[0] if rel_entry else None,
            title_beta=beta_entry[0] if beta_entry else None,
            source_kind=chosen[1] if (chosen := rel_entry or beta_entry) else "",
            in_rel=rel_entry is not None,
            in_beta=beta_entry is not None,
        )
        for text_key, locale in sorted(rel_titles.keys() | beta_map.keys())
        for rel_entry, beta_entry in (
            (rel_titles.get((text_key, locale)), beta_map.get((text_key, locale))),
        )
    ]
