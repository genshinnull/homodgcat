from __future__ import annotations

import contextlib
import itertools
import mmap
import sqlite3
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from operator import attrgetter
from pathlib import Path
from typing import Final, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import load_primary_activity_maps, open_readonly_sqlite
from homodgcat.core.codec import encode_msgpack
from homodgcat.core.tokenize import chs_alpha_sort_key
from homodgcat.core.types import CHANNELS, TEXT_SOURCE_RANK, Channel, Locale
from homodgcat.pipeline import sqlite_writer as sw

_CHS_ALPHA_PREFIX_LEN: Final = 32
_EN_ALPHA_PREFIX_LEN: Final = 80
_U32_MAX: Final = 0xFFFFFFFF
_U24_MASK: Final = 0xFFFFFF
_SQLITE_MMAP_BYTES: Final = 536_870_912
_SQLITE_CACHE_KB: Final = -65_536
_FETCH_BATCH_SIZE: Final = 8192

type _DialogueRow = tuple[int, int, int | None, int | None, int | None, str | None, int]
type _CollectionScopeEntry = tuple[str, str | None, tuple[str, ...]]
type _CollectionBothEntry = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
type _SubtitleScopeEntry = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
type _DocStreamRow = tuple[int, str, str, int, int]
type _RecStreamRow = tuple[int, int, str | None]

_REF_KIND_RANK_MAP: Final[dict[int, int]] = {
    bm.REF_KIND_DIALOGUE: 0,
    bm.REF_KIND_EXCEL: 1,
    bm.REF_KIND_NONE: 2,
}
_RK_BIT: Final[tuple[int, ...]] = tuple(
    1 << 0
    if code == bm.REF_KIND_DIALOGUE
    else 1 << 1
    if code == bm.REF_KIND_EXCEL
    else 1 << 2
    if code == bm.REF_KIND_NONE
    else 0
    for code in range(8)
)
_CODE_TO_SRC_NAME: Final[tuple[str, ...]] = tuple(bm.CODE_TO_TEXT_SOURCE[i] for i in range(3))
_CODE_TO_SRC_RANK: Final[tuple[int, ...]] = tuple(
    TEXT_SOURCE_RANK[bm.CODE_TO_TEXT_SOURCE[i]] for i in range(3)
)


def _build_scopes_by_flags() -> tuple[tuple[str, ...], ...]:
    table: list[tuple[str, ...]] = []
    for mask in range(8):
        names: list[str] = []
        if mask & 1:
            names.append("latest_rel")
        if mask & 2:
            names.append("latest_beta")
        if mask & 4:
            names.append("has_rel")
        table.append(tuple(names))
    return tuple(table)


def _build_ref_table() -> tuple[tuple[tuple[str, ...], int], ...]:
    table: list[tuple[tuple[str, ...], int]] = []
    bit_defs = (
        (
            _RK_BIT[bm.REF_KIND_DIALOGUE],
            bm.CODE_TO_REF_KIND[bm.REF_KIND_DIALOGUE],
            _REF_KIND_RANK_MAP[bm.REF_KIND_DIALOGUE],
        ),
        (
            _RK_BIT[bm.REF_KIND_EXCEL],
            bm.CODE_TO_REF_KIND[bm.REF_KIND_EXCEL],
            _REF_KIND_RANK_MAP[bm.REF_KIND_EXCEL],
        ),
        (
            _RK_BIT[bm.REF_KIND_NONE],
            bm.CODE_TO_REF_KIND[bm.REF_KIND_NONE],
            _REF_KIND_RANK_MAP[bm.REF_KIND_NONE],
        ),
    )
    for rel_bits in range(8):
        for beta_bits in range(8):
            scopes: list[str] = []
            best_rel = 3
            best_beta = 3
            for bit, label, rank in bit_defs:
                if rel_bits & bit:
                    scopes.append(f"rel:{label}")
                    best_rel = min(best_rel, rank)
                if beta_bits & bit:
                    scopes.append(f"beta:{label}")
                    best_beta = min(best_beta, rank)
            scopes.sort()
            ref_rank = best_rel if best_rel < 3 else best_beta
            table.append((tuple(scopes), ref_rank))
    return tuple(table)


_SCOPES_BY_FLAGS: Final = _build_scopes_by_flags()
_REF_TABLE: Final = _build_ref_table()


class _SharedIndexMetadata(msgspec.Struct, kw_only=True, gc=False):
    changelog_scopes_chs: dict[int, list[str]]
    changelog_scopes_en: dict[int, list[str]]
    excel_rel_names: dict[int, str]
    excel_beta_names: dict[int, str]
    excel_refs_by_key: dict[str, int | list[int]]
    has_dialogue: bool
    conversation_collection: dict[int, str]
    collection_rel_scopes: dict[str, _CollectionScopeEntry]
    collection_beta_scopes: dict[str, _CollectionScopeEntry]
    collection_both_scopes: dict[str, _CollectionBothEntry]
    subtitle_scopes_chs: dict[int, _SubtitleScopeEntry]
    subtitle_scopes_en: dict[int, _SubtitleScopeEntry]


_META_DECODER: Final = msgspec.msgpack.Decoder(_SharedIndexMetadata)
_DLG_BUCKET_DECODER: Final = msgspec.msgpack.Decoder(list[_DialogueRow])
_MEM_DOCS_DECODER: Final = msgspec.msgpack.Decoder(list[_DocStreamRow])
_MEM_RECS_BIN_DECODER: Final = msgspec.msgpack.Decoder(tuple[bytes, list[tuple[int, str]]])
_EMPTY_MSGPACK_LIST: Final = encode_msgpack([])
_worker_meta_cache: dict[str, _SharedIndexMetadata] = {}


def _scan_alpha_items(
    conn: sqlite3.Connection, where_sql: str, params: tuple[int | str, ...]
) -> tuple[dict[Locale, list[tuple[str, str, int]]], dict[Locale, tuple[int, int, int] | None]]:
    chs_items: list[tuple[str, str, int]] = []
    en_items: list[tuple[str, str, int]] = []
    append_chs = chs_items.append
    append_en = en_items.append
    chs_min = -1
    chs_max = -1
    chs_cnt = 0
    en_min = -1
    en_max = -1
    en_cnt = 0
    loc_chs = bm.LOCALE_CHS
    chs_cut = _CHS_ALPHA_PREFIX_LEN * 2
    en_cut = _EN_ALPHA_PREFIX_LEN + 16
    is_normalized = unicodedata.is_normalized
    normalize = unicodedata.normalize

    cur = conn.execute(
        f"SELECT doc_id, locale, text FROM distinct_texts WHERE {where_sql} ORDER BY doc_id",
        params,
    )
    while batch := cur.fetchmany(_FETCH_BATCH_SIZE):
        for doc_id, locale_code, text in batch:
            if locale_code == loc_chs:
                if chs_cnt == 0:
                    chs_min = doc_id
                chs_max = doc_id
                chs_cnt += 1
                if not text or (text[0].isspace() and not text.strip()):
                    continue
                key = chs_alpha_sort_key(text[:chs_cut], _CHS_ALPHA_PREFIX_LEN)
                append_chs((key, text[:_CHS_ALPHA_PREFIX_LEN], doc_id))
            else:
                if en_cnt == 0:
                    en_min = doc_id
                en_max = doc_id
                en_cnt += 1
                if not text or (text[0].isspace() and not text.strip()):
                    continue
                prefix = text[:en_cut]
                if prefix.isascii() or is_normalized("NFKC", prefix):
                    key = prefix.lower()
                else:
                    key = normalize("NFKC", prefix).lower()
                append_en((key, text[:_EN_ALPHA_PREFIX_LEN], doc_id))
    chs_items.sort()
    en_items.sort()
    return (
        {"CHS": chs_items, "EN": en_items},
        {
            "CHS": (chs_min, chs_max, chs_cnt) if chs_cnt else None,
            "EN": (en_min, en_max, en_cnt) if en_cnt else None,
        },
    )


def _open_conn(sqlite_path: Path) -> sqlite3.Connection:
    return open_readonly_sqlite(
        sqlite_path, cache_size=_SQLITE_CACHE_KB, mmap_size=_SQLITE_MMAP_BYTES
    )


def read_global_doc_id_bounds(sqlite_path: Path) -> tuple[int, int] | None:
    with closing(_open_conn(sqlite_path)) as conn:
        row = conn.execute("SELECT MIN(doc_id), MAX(doc_id) FROM distinct_texts").fetchone()
        return (
            None if row is None or row[0] is None or row[1] is None else (int(row[0]), int(row[1]))
        )


def compute_alpha_key_shard(
    sqlite_path: Path, doc_id_lo: int, doc_id_hi: int
) -> tuple[bytes, bytes, tuple[int, int, int] | None, tuple[int, int, int] | None]:
    with closing(_open_conn(sqlite_path)) as conn:
        items, bounds = _scan_alpha_items(
            conn, "doc_id >= ? AND doc_id < ?", (doc_id_lo, doc_id_hi)
        )
    return encode_msgpack(items["CHS"]), encode_msgpack(items["EN"]), bounds["CHS"], bounds["EN"]


def split_distinct_texts_by_locale(
    distinct_texts: Sequence[bm.DistinctTextRow],
) -> dict[Locale, list[bm.DistinctTextRow]]:
    by_locale: dict[Locale, list[bm.DistinctTextRow]] = {"CHS": [], "EN": []}
    chs_list = by_locale["CHS"]
    en_list = by_locale["EN"]
    chs_append = chs_list.append
    en_append = en_list.append
    chs_prev = -1
    en_prev = -1
    chs_sorted = True
    en_sorted = True
    for row in distinct_texts:
        doc_id = row.doc_id
        if row.locale == "CHS":
            if doc_id < chs_prev:
                chs_sorted = False
            chs_prev = doc_id
            chs_append(row)
        elif row.locale == "EN":
            if doc_id < en_prev:
                en_sorted = False
            en_prev = doc_id
            en_append(row)
        else:
            raise sqlite3.IntegrityError(
                f"CHECK constraint failed for distinct_texts: "
                f"locale={row.locale!r}, source={row.text_source!r}"
            )
    if not chs_sorted:
        chs_list.sort(key=attrgetter("doc_id"))
    if not en_sorted:
        en_list.sort(key=attrgetter("doc_id"))
    return by_locale


def split_slice_bounds(
    total: int, num_shards: int, *, starters: bool = False
) -> list[tuple[int, int]]:
    if total <= 0:
        return []
    if starters and total > 80_000 and num_shards > 5:
        cuts = (0, 6_000, 18_000, 38_000, 68_000)
        rem_shards = max(1, num_shards - 4)
        rem_total = total - cuts[-1]
        step = (rem_total + rem_shards - 1) // rem_shards
        return [
            *itertools.pairwise(cuts),
            *((cur, min(total, cur + step)) for cur in range(cuts[-1], total, step)),
        ]
    shards = max(1, min(num_shards, total))
    step = (total + shards - 1) // shards
    return [(cur, min(total, cur + step)) for cur in range(0, total, step)]


def write_locale_doc_shard(rows: Sequence[bm.DistinctTextRow], out_path: Path) -> tuple[int, int]:
    source_map = bm.TEXT_SOURCE_TO_CODE
    packed: list[_DocStreamRow] = []
    append = packed.append
    for row in rows:
        try:
            src_code = source_map[row.text_source]
        except KeyError:
            raise sqlite3.IntegrityError(
                f"CHECK constraint failed for distinct_texts: "
                f"locale={row.locale!r}, source={row.text_source!r}"
            ) from None
        text = row.text
        if not text or (text[0].isspace() and not text.strip()):
            continue
        doc_flags = (
            src_code
            | (4 if row.in_latest_rel else 0)
            | (8 if row.in_latest_beta else 0)
            | (16 if row.has_rel else 0)
        )
        append((row.doc_id, text, row.ruby_json, row.value_first_seen_code, doc_flags))
    out_path.write_bytes(encode_msgpack(packed) if packed else _EMPTY_MSGPACK_LIST)
    return rows[0].doc_id, rows[-1].doc_id + 1


def compute_alpha_key_from_mem_shard(shard_path: Path, locale: Locale) -> bytes:
    rows = _MEM_DOCS_DECODER.decode(shard_path.read_bytes())
    items: list[tuple[str, str, int]] = []
    append = items.append
    if locale == "CHS":
        chs_cut = _CHS_ALPHA_PREFIX_LEN * 2
        for doc_id, text, _, _, _ in rows:
            if not text or (text[0].isspace() and not text.strip()):
                continue
            key = chs_alpha_sort_key(text[:chs_cut], _CHS_ALPHA_PREFIX_LEN)
            append((key, text[:_CHS_ALPHA_PREFIX_LEN], doc_id))
    else:
        en_cut = _EN_ALPHA_PREFIX_LEN + 16
        is_normalized = unicodedata.is_normalized
        normalize = unicodedata.normalize
        for doc_id, text, _, _, _ in rows:
            if not text or (text[0].isspace() and not text.strip()):
                continue
            prefix = text[:en_cut]
            if prefix.isascii() or is_normalized("NFKC", prefix):
                key = prefix.lower()
            else:
                key = normalize("NFKC", prefix).lower()
            append((key, text[:_EN_ALPHA_PREFIX_LEN], doc_id))
    items.sort()
    return encode_msgpack(items)


def write_alpha_key_part_from_mem_shard(shard_path: Path, locale: Locale, out_path: Path) -> Path:
    out_path.write_bytes(compute_alpha_key_from_mem_shard(shard_path, locale))
    return out_path


def _build_collection_scope_maps(
    conversation_collection: Mapping[int, str],
    collection_chapter: Mapping[Channel, Mapping[str, int]],
    collection_activities: Mapping[Channel, Mapping[str, set[int]]],
) -> tuple[
    dict[str, _CollectionScopeEntry],
    dict[str, _CollectionScopeEntry],
    dict[str, _CollectionBothEntry],
]:
    collection_rel_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_beta_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_both_scopes: dict[str, _CollectionBothEntry] = {}
    unique_collections = set(conversation_collection.values())
    rel_ch_map = collection_chapter["REL"]
    beta_ch_map = collection_chapter["BETA"]
    rel_act_map = collection_activities["REL"]
    beta_act_map = collection_activities["BETA"]
    for col_id in unique_collections:
        r_col = f"rel:{col_id}"
        b_col = f"beta:{col_id}"
        r_ch = rel_ch_map.get(col_id)
        r_ch_str = f"rel:{r_ch}" if r_ch is not None else None
        r_acts = rel_act_map.get(col_id)
        r_act_tup = tuple(sorted(f"rel:{aid}" for aid in r_acts)) if r_acts else ()
        collection_rel_scopes[col_id] = (r_col, r_ch_str, r_act_tup)

        b_ch = beta_ch_map.get(col_id)
        b_ch_str = f"beta:{b_ch}" if b_ch is not None else None
        b_acts = beta_act_map.get(col_id)
        b_act_tup = tuple(sorted(f"beta:{aid}" for aid in b_acts)) if b_acts else ()
        collection_beta_scopes[col_id] = (b_col, b_ch_str, b_act_tup)

        both_chs = tuple(s for s in (b_ch_str, r_ch_str) if s is not None)
        both_acts = (*b_act_tup, *r_act_tup)
        collection_both_scopes[col_id] = ((b_col, r_col), both_chs, both_acts)
    return collection_rel_scopes, collection_beta_scopes, collection_both_scopes


def _load_shared_metadata(conn: sqlite3.Connection) -> _SharedIndexMetadata:
    chs_cl: dict[int, set[str]] = defaultdict(set)
    en_cl: dict[int, set[str]] = defaultdict(set)
    loc_chs = bm.LOCALE_CHS
    cur = conn.execute(
        "SELECT DISTINCT locale, channel, change_kind, old_doc_id, new_doc_id "
        "FROM changelog_entries"
    )
    while batch := cur.fetchmany(_FETCH_BATCH_SIZE):
        for locale_code, channel_raw, kind, old_id, new_id in batch:
            target = chs_cl if locale_code == loc_chs else en_cl
            prefix = "beta" if channel_raw == "BETA" else "rel"
            target[new_id].add(f"{prefix}:{kind}")
            if kind == "modified" and old_id is not None:
                target[old_id].add(f"{prefix}:modified_old")

    excel_rel_names: dict[int, str] = {}
    excel_beta_names: dict[int, str] = {}
    for file_id, filename in conn.execute("SELECT file_id, filename FROM excel_files"):
        excel_rel_names[file_id] = f"rel:{filename}"
        excel_beta_names[file_id] = f"beta:{filename}"

    excel_refs: dict[str, int | list[int]] = {}
    if excel_rel_names:
        get_ref = excel_refs.get
        cur = conn.execute("SELECT text_key, file_id, in_rel, in_beta FROM text_excel_refs")
        while batch := cur.fetchmany(_FETCH_BATCH_SIZE):
            for text_key, file_id, in_rel, in_beta in batch:
                packed = (file_id << 2) | (2 if in_rel else 0) | (1 if in_beta else 0)
                if (existing := get_ref(text_key)) is None:
                    excel_refs[text_key] = packed
                elif isinstance(existing, int):
                    excel_refs[text_key] = [existing, packed]
                else:
                    existing.append(packed)

    conversation_collection: dict[int, str] = {}
    collection_rel_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_beta_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_both_scopes: dict[str, _CollectionBothEntry] = {}
    subtitle_scopes_chs: dict[int, _SubtitleScopeEntry] = {}
    subtitle_scopes_en: dict[int, _SubtitleScopeEntry] = {}
    has_dialogue = (
        conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None
        or conn.execute("SELECT 1 FROM quest_subtitles LIMIT 1").fetchone() is not None
    )
    if has_dialogue:
        cur = conn.execute("SELECT conversation_id, collection_id FROM conversations")
        while batch := cur.fetchmany(_FETCH_BATCH_SIZE):
            conversation_collection.update(batch)

        collection_chapter: dict[Channel, dict[str, int]] = {"REL": {}, "BETA": {}}
        for raw_ch, collection_id, chapter_id in conn.execute(
            "SELECT channel, collection_id, chapter_id FROM quests WHERE chapter_id IS NOT NULL"
        ):
            ch: Channel = "BETA" if raw_ch == "BETA" else "REL"
            collection_chapter[ch][collection_id] = chapter_id

        collection_activities: dict[Channel, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
        for ch in CHANNELS:
            collection_activities[ch], _ = load_primary_activity_maps(conn, ch)

        collection_rel_scopes, collection_beta_scopes, collection_both_scopes = (
            _build_collection_scope_maps(
                conversation_collection, collection_chapter, collection_activities
            )
        )

        sub_acc: dict[Locale, dict[int, tuple[set[str], set[str], set[str]]]] = {
            "CHS": {},
            "EN": {},
        }
        for raw_ch, col_id, ch_id, doc_chs, doc_en in conn.execute(
            "SELECT qs.channel, q.collection_id, q.chapter_id, qs.doc_id_chs, qs.doc_id_en "
            "FROM quest_subtitles qs "
            "JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id"
        ):
            ch = "BETA" if raw_ch == "BETA" else "REL"
            prefix = "beta" if ch == "BETA" else "rel"
            col_scope = f"{prefix}:{col_id}"
            ch_scope = f"{prefix}:{ch_id}" if ch_id is not None else None
            act_ids = collection_activities[ch].get(col_id)
            act_scopes = tuple(f"{prefix}:{aid}" for aid in act_ids) if act_ids else ()
            for loc_name, sub_doc_id in (("CHS", doc_chs), ("EN", doc_en)):
                if sub_doc_id is None:
                    continue
                loc_map = sub_acc[loc_name]
                if (triple := loc_map.get(sub_doc_id)) is None:
                    triple = (set(), set(), set())
                    loc_map[sub_doc_id] = triple
                triple[0].add(col_scope)
                if ch_scope is not None:
                    triple[1].add(ch_scope)
                if act_scopes:
                    triple[2].update(act_scopes)

        subtitle_scopes_chs = {
            doc_id: (tuple(sorted(cols)), tuple(sorted(chs)), tuple(sorted(acts)))
            for doc_id, (cols, chs, acts) in sub_acc["CHS"].items()
        }
        subtitle_scopes_en = {
            doc_id: (tuple(sorted(cols)), tuple(sorted(chs)), tuple(sorted(acts)))
            for doc_id, (cols, chs, acts) in sub_acc["EN"].items()
        }

    return _SharedIndexMetadata(
        changelog_scopes_chs={doc_id: sorted(vals) for doc_id, vals in chs_cl.items()},
        changelog_scopes_en={doc_id: sorted(vals) for doc_id, vals in en_cl.items()},
        excel_rel_names=excel_rel_names,
        excel_beta_names=excel_beta_names,
        excel_refs_by_key=excel_refs,
        has_dialogue=has_dialogue,
        conversation_collection=conversation_collection,
        collection_rel_scopes=collection_rel_scopes,
        collection_beta_scopes=collection_beta_scopes,
        collection_both_scopes=collection_both_scopes,
        subtitle_scopes_chs=subtitle_scopes_chs,
        subtitle_scopes_en=subtitle_scopes_en,
    )


def prepare_in_memory_stream_data_with_buckets(
    tmp_dir: Path,
    *,
    changelog_entries: Sequence[bm.ChangelogEntryRow],
    prepared_text: sw.PreparedTextWriteData,
    prepared_dialogue: sw.PreparedDialogueWriteData | None,
    shard_ranges_by_locale: Mapping[Locale, Sequence[tuple[int, int]]],
) -> tuple[Path, dict[Locale, list[Path | None]]]:
    chs_cl: dict[int, set[str]] = defaultdict(set)
    en_cl: dict[int, set[str]] = defaultdict(set)
    for entry in changelog_entries:
        target = chs_cl if entry.locale == "CHS" else en_cl
        prefix = "beta" if entry.channel == "BETA" else "rel"
        target[entry.new_doc_id].add(f"{prefix}:{entry.change_kind}")
        if entry.change_kind == "modified" and entry.old_doc_id is not None:
            target[entry.old_doc_id].add(f"{prefix}:modified_old")

    excel_rel_names: dict[int, str] = {}
    excel_beta_names: dict[int, str] = {}
    for row in prepared_text.excel_file_tuples:
        file_id = cast("int", row[0])
        filename = cast("str", row[1])
        excel_rel_names[file_id] = f"rel:{filename}"
        excel_beta_names[file_id] = f"beta:{filename}"

    excel_refs: dict[str, int | list[int]] = {}
    if excel_rel_names:
        get_ref = excel_refs.get
        for text_key, file_id, in_rel, in_beta, *_ in prepared_text.ref_tuples:
            packed = (file_id << 2) | (2 if in_rel else 0) | (1 if in_beta else 0)
            if (existing := get_ref(text_key)) is None:
                excel_refs[text_key] = packed
            elif isinstance(existing, int):
                excel_refs[text_key] = [existing, packed]
            else:
                existing.append(packed)

    conversation_collection: dict[int, str] = {}
    collection_rel_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_beta_scopes: dict[str, _CollectionScopeEntry] = {}
    collection_both_scopes: dict[str, _CollectionBothEntry] = {}
    subtitle_scopes_chs: dict[int, _SubtitleScopeEntry] = {}
    subtitle_scopes_en: dict[int, _SubtitleScopeEntry] = {}
    has_dialogue = prepared_dialogue is not None and (
        bool(prepared_dialogue.unified_lines)
        or any(res.quest_subtitles for res in prepared_dialogue.by_channel.values())
    )
    chs_ranges = shard_ranges_by_locale.get("CHS", ())
    en_ranges = shard_ranges_by_locale.get("EN", ())
    dlg_buckets_by_locale: dict[Locale, list[Path | None]] = {
        "CHS": [None] * len(chs_ranges),
        "EN": [None] * len(en_ranges),
    }

    if has_dialogue:
        assert prepared_dialogue is not None
        conversation_collection = {
            conv_id: header[1] for conv_id, header, _ in prepared_dialogue.unified_convs
        }
        collection_chapter: dict[Channel, dict[str, int]] = {"REL": {}, "BETA": {}}
        collection_activities: dict[Channel, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
        quest_info_by_channel: dict[Channel, dict[int, tuple[str, int | None]]] = {}
        for ch in CHANNELS:
            if (res := prepared_dialogue.by_channel.get(ch)) is None:
                continue
            chapter_quests: dict[int, list[int]] = defaultdict(list)
            col_acts: dict[str, set[int]] = defaultdict(set)
            q_info: dict[int, tuple[str, int | None]] = {}
            for quest in res.quests:
                qid = quest.quest_id
                q_info[qid] = (quest.collection_id, quest.chapter_id)
                if quest.chapter_id is not None:
                    collection_chapter[ch][quest.collection_id] = quest.chapter_id
                    chapter_quests[quest.chapter_id].append(qid)
                if quest.activity_id is not None:
                    col_acts[f"quest:{qid}"].add(quest.activity_id)
            quest_info_by_channel[ch] = q_info
            for link in res.activity_links:
                aid, kind_str, target_id_str = link.activity_id, link.target_kind, link.target_id
                if kind_str == "activity_talk":
                    col_acts[target_id_str].add(aid)
                elif kind_str == "quest" and target_id_str.isascii() and target_id_str.isdigit():
                    col_acts[f"quest:{int(target_id_str)}"].add(aid)
                elif kind_str == "chapter" and target_id_str.isascii() and target_id_str.isdigit():
                    for qid in chapter_quests.get(int(target_id_str), ()):
                        col_acts[f"quest:{qid}"].add(aid)
            collection_activities[ch] = dict(col_acts)

        collection_rel_scopes, collection_beta_scopes, collection_both_scopes = (
            _build_collection_scope_maps(
                conversation_collection, collection_chapter, collection_activities
            )
        )

        sub_acc: dict[Locale, dict[int, tuple[set[str], set[str], set[str]]]] = {
            "CHS": {},
            "EN": {},
        }
        for ch in CHANNELS:
            if (res := prepared_dialogue.by_channel.get(ch)) is None or not res.quest_subtitles:
                continue
            prefix = "beta" if ch == "BETA" else "rel"
            q_info = quest_info_by_channel[ch]
            act_map = collection_activities[ch]
            for qs in res.quest_subtitles:
                if (q_entry := q_info.get(qs.quest_id)) is None:
                    continue
                col_id, ch_id = q_entry
                col_scope = f"{prefix}:{col_id}"
                ch_scope = f"{prefix}:{ch_id}" if ch_id is not None else None
                act_ids = act_map.get(col_id)
                act_scopes = tuple(f"{prefix}:{aid}" for aid in act_ids) if act_ids else ()
                for loc_name, sub_doc_id in (("CHS", qs.doc_id_chs), ("EN", qs.doc_id_en)):
                    if sub_doc_id is None:
                        continue
                    loc_map = sub_acc[loc_name]
                    if (triple := loc_map.get(sub_doc_id)) is None:
                        triple = (set(), set(), set())
                        loc_map[sub_doc_id] = triple
                    triple[0].add(col_scope)
                    if ch_scope is not None:
                        triple[1].add(ch_scope)
                    if act_scopes:
                        triple[2].update(act_scopes)

        subtitle_scopes_chs = {
            doc_id: (tuple(sorted(cols)), tuple(sorted(chs)), tuple(sorted(acts)))
            for doc_id, (cols, chs, acts) in sub_acc["CHS"].items()
        }
        subtitle_scopes_en = {
            doc_id: (tuple(sorted(cols)), tuple(sorted(chs)), tuple(sorted(acts)))
            for doc_id, (cols, chs, acts) in sub_acc["EN"].items()
        }

        n_chs = len(chs_ranges)
        n_en = len(en_ranges)
        chs_starts = [lo for lo, _ in chs_ranges]
        chs_ends = [hi for _, hi in chs_ranges]
        en_starts = [lo for lo, _ in en_ranges]
        en_ends = [hi for _, hi in en_ranges]
        chs_buckets: list[list[_DialogueRow]] = [[] for _ in range(n_chs)]
        en_buckets: list[list[_DialogueRow]] = [[] for _ in range(n_en)]
        for (_, conv_id, payload, in_rel), in_beta in zip(
            prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
        ):
            d_chs = payload[4]
            d_en = payload[5]
            if d_chs is None and d_en is None:
                continue
            role_raw = payload[10]
            role_str = stripped if role_raw is not None and (stripped := role_raw.strip()) else None
            flags = in_rel | (in_beta << 1)
            s1, s2, s3 = payload[6], payload[7], payload[8]
            if d_chs is not None and n_chs:
                idx = bisect_right(chs_starts, d_chs) - 1
                if 0 <= idx < n_chs and d_chs < chs_ends[idx]:
                    chs_buckets[idx].append((d_chs, conv_id, s1, s2, s3, role_str, flags))
            if d_en is not None and n_en:
                idx = bisect_right(en_starts, d_en) - 1
                if 0 <= idx < n_en and d_en < en_ends[idx]:
                    en_buckets[idx].append((d_en, conv_id, s1, s2, s3, role_str, flags))
        for locale, buckets in (("CHS", chs_buckets), ("EN", en_buckets)):
            prefix = locale.lower()
            out_paths = dlg_buckets_by_locale[locale]
            for idx, bucket in enumerate(buckets):
                if bucket:
                    out_path = tmp_dir / f"dlg_{prefix}_{idx}.bin"
                    out_path.write_bytes(encode_msgpack(bucket))
                    out_paths[idx] = out_path
                    bucket.clear()

    meta = _SharedIndexMetadata(
        changelog_scopes_chs={doc_id: sorted(vals) for doc_id, vals in chs_cl.items()},
        changelog_scopes_en={doc_id: sorted(vals) for doc_id, vals in en_cl.items()},
        excel_rel_names=excel_rel_names,
        excel_beta_names=excel_beta_names,
        excel_refs_by_key=excel_refs,
        has_dialogue=has_dialogue,
        conversation_collection=conversation_collection,
        collection_rel_scopes=collection_rel_scopes,
        collection_beta_scopes=collection_beta_scopes,
        collection_both_scopes=collection_both_scopes,
        subtitle_scopes_chs=subtitle_scopes_chs,
        subtitle_scopes_en=subtitle_scopes_en,
    )
    meta_path = tmp_dir / "shared_meta.bin"
    meta_path.write_bytes(encode_msgpack(meta))
    return meta_path, dlg_buckets_by_locale


def prepare_parallel_stream_data(
    sqlite_path: Path, tmp_dir: Path
) -> tuple[Path, dict[Locale, list[_DialogueRow]] | None]:
    resolved = Path(sqlite_path).resolve()
    meta_path = tmp_dir / "shared_meta.bin"
    with closing(_open_conn(resolved)) as conn:
        meta = _load_shared_metadata(conn)
        meta_path.write_bytes(encode_msgpack(meta))
        if not meta.has_dialogue:
            return meta_path, None
        chs_rows: list[_DialogueRow] = []
        en_rows: list[_DialogueRow] = []
        append_chs = chs_rows.append
        append_en = en_rows.append
        cur = conn.execute(
            "SELECT doc_id_chs, doc_id_en, conversation_id, speaker_id, "
            "override_speaker_id, title_speaker_id, talk_role_id, "
            "(in_rel | (in_beta << 1)) FROM dialogue_lines"
        )
        while batch := cur.fetchmany(_FETCH_BATCH_SIZE * 2):
            for d_chs, d_en, conv_id, s1, s2, s3, role_raw, flags in batch:
                role_str = (
                    stripped if role_raw is not None and (stripped := role_raw.strip()) else None
                )
                if d_chs is not None:
                    append_chs((d_chs, conv_id, s1, s2, s3, role_str, flags))
                if d_en is not None:
                    append_en((d_en, conv_id, s1, s2, s3, role_str, flags))
        return meta_path, {"CHS": chs_rows, "EN": en_rows}


def write_dialogue_buckets(
    rows: Sequence[_DialogueRow],
    ranges: Sequence[tuple[int, int]],
    tmp_dir: Path,
    locale: Locale,
) -> list[Path | None]:
    if not ranges:
        return []
    if not rows:
        return [None] * len(ranges)
    n_shards = len(ranges)
    starts = [lo for lo, _ in ranges]
    ends = [hi for _, hi in ranges]
    buckets: list[list[_DialogueRow]] = [[] for _ in range(n_shards)]
    for row in rows:
        doc_id = row[0]
        idx = bisect_right(starts, doc_id) - 1
        if 0 <= idx < n_shards and doc_id < ends[idx]:
            buckets[idx].append(row)
    prefix = locale.lower()
    paths: list[Path | None] = []
    for idx, bucket in enumerate(buckets):
        if not bucket:
            paths.append(None)
            continue
        out_path = tmp_dir / f"dlg_{prefix}_{idx}.bin"
        out_path.write_bytes(encode_msgpack(bucket))
        paths.append(out_path)
    return paths


def _finish_set[T: (int, str)](vals: set[T]) -> list[T]:
    return sorted(vals) if len(vals) > 1 else list(vals)


def _load_dialogue_bucket_map(
    bucket_path: Path, *, unlink: bool = True
) -> dict[int, _DialogueRow | list[_DialogueRow]]:
    try:
        rows = _DLG_BUCKET_DECODER.decode(bucket_path.read_bytes())
    finally:
        if unlink:
            bucket_path.unlink(missing_ok=True)
    by_doc: dict[int, _DialogueRow | list[_DialogueRow]] = {}
    get_doc = by_doc.get
    for row in rows:
        doc_id = row[0]
        if (existing := get_doc(doc_id)) is None:
            by_doc[doc_id] = row
        elif isinstance(existing, list):
            existing.append(row)
        else:
            by_doc[doc_id] = [existing, row]
    return by_doc


def _iter_doc_payloads_from_batches(
    locale: Locale,
    doc_batches: Iterator[Sequence[_DocStreamRow]],
    rec_batches: Iterator[Sequence[_RecStreamRow]],
    *,
    alpha_ranks: memoryview | Mapping[int, int] | None,
    alpha_base_id: int,
    meta: _SharedIndexMetadata,
    dialogue_by_doc: dict[int, _DialogueRow | list[_DialogueRow]] | None = None,
    dialogue_cur: sqlite3.Cursor | None = None,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    next_dialogue: _DialogueRow | None = (
        next(dialogue_cur, None) if dialogue_cur is not None else None
    )
    rec_batch: Sequence[_RecStreamRow] = next(rec_batches, ())
    rec_idx = 0
    rec_len = len(rec_batch)

    changelog_get = (
        meta.changelog_scopes_chs.get if locale == "CHS" else meta.changelog_scopes_en.get
    )
    excel_rel_names = meta.excel_rel_names
    excel_beta_names = meta.excel_beta_names
    excel_refs_get = meta.excel_refs_by_key.get
    conv_coll_get = meta.conversation_collection.get
    col_rel_get = meta.collection_rel_scopes.get
    col_beta_get = meta.collection_beta_scopes.get
    col_both_get = meta.collection_both_scopes.get
    subtitle_get = meta.subtitle_scopes_chs.get if locale == "CHS" else meta.subtitle_scopes_en.get
    dlg_get = dialogue_by_doc.get if dialogue_by_doc is not None else None
    alpha_view = alpha_ranks if isinstance(alpha_ranks, memoryview) else None
    alpha_view_len = len(alpha_view) if alpha_view is not None else 0
    alpha_map_get = alpha_ranks.get if isinstance(alpha_ranks, Mapping) else None

    rk_bit = _RK_BIT
    ref_table = _REF_TABLE
    scopes_by_flags = _SCOPES_BY_FLAGS
    code_to_src_name = _CODE_TO_SRC_NAME
    code_to_src_rank = _CODE_TO_SRC_RANK
    src_textmap = bm.TEXT_SOURCE_TEXTMAP
    src_subtitle = bm.TEXT_SOURCE_SUBTITLE
    rk_excel = bm.REF_KIND_EXCEL
    u32_max = _U32_MAX
    u24_mask = _U24_MASK

    for doc_batch in doc_batches:
        for doc_id, text, ruby_json, value_first_seen_code, doc_flags in doc_batch:
            if not text or (text[0].isspace() and not text.strip()):
                continue
            src_code = doc_flags & 3
            is_textmap = src_code == src_textmap

            while rec_len and rec_batch[rec_idx][0] < doc_id:
                rec_idx += 1
                if rec_idx == rec_len:
                    rec_batch = next(rec_batches, ())
                    rec_idx = 0
                    rec_len = len(rec_batch)

            codes_all: list[int] | None = None
            codes_rel: list[int] | None = None
            codes_lrel: list[int] | None = None
            codes_lbeta: list[int] | None = None
            rel_bits = 0
            beta_bits = 0
            excel_scopes: set[str] | None = None

            if rec_len and rec_batch[rec_idx][0] == doc_id:
                first_row = rec_batch[rec_idx]
                rec_idx += 1
                if rec_idx == rec_len:
                    rec_batch = next(rec_batches, ())
                    rec_idx = 0
                    rec_len = len(rec_batch)

                _, packed_rec, excel_text_key = first_row
                pair_code = packed_rec >> 9
                if not rec_len or rec_batch[rec_idx][0] != doc_id:
                    codes_all = [pair_code]
                    if packed_rec & 4:
                        codes_rel = [pair_code]
                    if packed_rec & 1:
                        codes_lrel = [pair_code]
                    if packed_rec & 2:
                        codes_lbeta = [pair_code]
                    if is_textmap:
                        rk_rel_code = (packed_rec >> 3) & 7
                        rk_beta_code = (packed_rec >> 6) & 7
                        rel_bits = rk_bit[rk_rel_code]
                        beta_bits = rk_bit[rk_beta_code]
                        if (
                            excel_text_key is not None
                            and (packed_refs := excel_refs_get(excel_text_key)) is not None
                        ):
                            excel_scopes = set()
                            add_excel = excel_scopes.add
                            want_rel = rk_rel_code == rk_excel
                            want_beta = rk_beta_code == rk_excel
                            if isinstance(packed_refs, int):
                                fid = packed_refs >> 2
                                if want_rel and (packed_refs & 2):
                                    add_excel(excel_rel_names[fid])
                                if want_beta and (packed_refs & 1):
                                    add_excel(excel_beta_names[fid])
                            else:
                                for packed in packed_refs:
                                    fid = packed >> 2
                                    if want_rel and (packed & 2):
                                        add_excel(excel_rel_names[fid])
                                    if want_beta and (packed & 1):
                                        add_excel(excel_beta_names[fid])
                else:
                    all_first = pair_code
                    all_extra: set[int] | None = None
                    rel_first = pair_code if (packed_rec & 4) else -1
                    rel_extra: set[int] | None = None
                    lrel_first = pair_code if (packed_rec & 1) else -1
                    lrel_extra: set[int] | None = None
                    lbeta_first = pair_code if (packed_rec & 2) else -1
                    lbeta_extra: set[int] | None = None
                    if is_textmap:
                        rk_rel_code = (packed_rec >> 3) & 7
                        rk_beta_code = (packed_rec >> 6) & 7
                        rel_bits = rk_bit[rk_rel_code]
                        beta_bits = rk_bit[rk_beta_code]
                        if (
                            excel_text_key is not None
                            and (packed_refs := excel_refs_get(excel_text_key)) is not None
                        ):
                            excel_scopes = set()
                            add_excel = excel_scopes.add
                            want_rel = rk_rel_code == rk_excel
                            want_beta = rk_beta_code == rk_excel
                            if isinstance(packed_refs, int):
                                fid = packed_refs >> 2
                                if want_rel and (packed_refs & 2):
                                    add_excel(excel_rel_names[fid])
                                if want_beta and (packed_refs & 1):
                                    add_excel(excel_beta_names[fid])
                            else:
                                for packed in packed_refs:
                                    fid = packed >> 2
                                    if want_rel and (packed & 2):
                                        add_excel(excel_rel_names[fid])
                                    if want_beta and (packed & 1):
                                        add_excel(excel_beta_names[fid])

                    while rec_len:
                        rec_row = rec_batch[rec_idx]
                        if rec_row[0] != doc_id:
                            break
                        _, packed_rec, excel_text_key = rec_row
                        pair_code = packed_rec >> 9
                        if all_extra is not None:
                            all_extra.add(pair_code)
                        elif pair_code != all_first:
                            all_extra = {all_first, pair_code}
                        if packed_rec & 4:
                            if rel_first < 0:
                                rel_first = pair_code
                            elif rel_extra is not None:
                                rel_extra.add(pair_code)
                            elif pair_code != rel_first:
                                rel_extra = {rel_first, pair_code}
                        if packed_rec & 1:
                            if lrel_first < 0:
                                lrel_first = pair_code
                            elif lrel_extra is not None:
                                lrel_extra.add(pair_code)
                            elif pair_code != lrel_first:
                                lrel_extra = {lrel_first, pair_code}
                        if packed_rec & 2:
                            if lbeta_first < 0:
                                lbeta_first = pair_code
                            elif lbeta_extra is not None:
                                lbeta_extra.add(pair_code)
                            elif pair_code != lbeta_first:
                                lbeta_extra = {lbeta_first, pair_code}
                        if is_textmap:
                            rk_rel_code = (packed_rec >> 3) & 7
                            rk_beta_code = (packed_rec >> 6) & 7
                            rel_bits |= rk_bit[rk_rel_code]
                            beta_bits |= rk_bit[rk_beta_code]
                            if (
                                excel_text_key is not None
                                and (packed_refs := excel_refs_get(excel_text_key)) is not None
                            ):
                                if excel_scopes is None:
                                    excel_scopes = set()
                                add_excel = excel_scopes.add
                                want_rel = rk_rel_code == rk_excel
                                want_beta = rk_beta_code == rk_excel
                                if isinstance(packed_refs, int):
                                    fid = packed_refs >> 2
                                    if want_rel and (packed_refs & 2):
                                        add_excel(excel_rel_names[fid])
                                    if want_beta and (packed_refs & 1):
                                        add_excel(excel_beta_names[fid])
                                else:
                                    for packed in packed_refs:
                                        fid = packed >> 2
                                        if want_rel and (packed & 2):
                                            add_excel(excel_rel_names[fid])
                                        if want_beta and (packed & 1):
                                            add_excel(excel_beta_names[fid])
                        rec_idx += 1
                        if rec_idx == rec_len:
                            rec_batch = next(rec_batches, ())
                            rec_idx = 0
                            rec_len = len(rec_batch)

                    codes_all = [all_first] if all_extra is None else sorted(all_extra)
                    if rel_first >= 0:
                        codes_rel = [rel_first] if rel_extra is None else sorted(rel_extra)
                    if lrel_first >= 0:
                        codes_lrel = [lrel_first] if lrel_extra is None else sorted(lrel_extra)
                    if lbeta_first >= 0:
                        codes_lbeta = [lbeta_first] if lbeta_extra is None else sorted(lbeta_extra)

            src_rank = code_to_src_rank[src_code]
            if is_textmap:
                ref_scopes_tuple, ref_rank = ref_table[(rel_bits << 3) | beta_bits]
            else:
                ref_scopes_tuple, ref_rank = (), 0

            if alpha_view is not None:
                rank_idx = doc_id - alpha_base_id
                alpha_rank = int(alpha_view[rank_idx]) if 0 <= rank_idx < alpha_view_len else 0
            elif alpha_map_get is not None:
                alpha_rank = alpha_map_get(doc_id, 0)
            else:
                alpha_rank = 0

            masked_first_seen = (value_first_seen_code & u24_mask) << 36
            masked_doc_id = doc_id & u32_max
            doc: dict[str, object] = {
                "doc_id": doc_id,
                "browse_newest_key": (
                    masked_first_seen
                    | ((3 - src_rank) << 34)
                    | ((3 - ref_rank) << 32)
                    | (u32_max - masked_doc_id)
                ),
                "browse_oldest_key": (
                    masked_first_seen | (src_rank << 34) | (ref_rank << 32) | masked_doc_id
                ),
                "alpha_rank": alpha_rank,
                "length_sort_key": (min(len(text), u32_max) << 32) | masked_doc_id,
                "text_source": code_to_src_name[src_code],
                "value_first_seen_code": value_first_seen_code,
            }
            if scopes_tuple := scopes_by_flags[(doc_flags >> 2) & 7]:
                doc["scopes"] = list(scopes_tuple)
            if changelog_scopes := changelog_get(doc_id):
                doc["changelog_scopes"] = changelog_scopes
            if codes_all is not None:
                doc["pair_first_seen_codes_all"] = codes_all
            if codes_rel is not None:
                doc["pair_first_seen_codes_rel"] = codes_rel
            if codes_lrel is not None:
                doc["pair_first_seen_codes_latest_rel"] = codes_lrel
            if codes_lbeta is not None:
                doc["pair_first_seen_codes_latest_beta"] = codes_lbeta
            if ref_scopes_tuple:
                doc["ref_scopes"] = list(ref_scopes_tuple)
            if excel_scopes:
                doc["excel_scopes"] = _finish_set(excel_scopes)

            if dlg_get is not None:
                if (dlg_entry := dlg_get(doc_id)) is not None:
                    if not isinstance(dlg_entry, list) and src_code != src_subtitle:
                        _, conv_id, s1, s2, s3, role_str, dlg_flags = dlg_entry
                        if dlg_flags == 3:
                            if s2 is None and s3 is None:
                                if s1 is not None:
                                    doc["speaker_scopes"] = [f"beta:{s1}", f"rel:{s1}"]
                            else:
                                spks: set[str] = set()
                                if s1 is not None:
                                    spks.add(f"beta:{s1}")
                                    spks.add(f"rel:{s1}")
                                if s2 is not None:
                                    spks.add(f"beta:{s2}")
                                    spks.add(f"rel:{s2}")
                                if s3 is not None:
                                    spks.add(f"beta:{s3}")
                                    spks.add(f"rel:{s3}")
                                doc["speaker_scopes"] = sorted(spks)
                            if role_str is not None:
                                doc["talk_role_scopes"] = [f"beta:{role_str}", f"rel:{role_str}"]
                            if (col_id := conv_coll_get(conv_id)) is not None and (
                                b_scope := col_both_get(col_id)
                            ) is not None:
                                doc["collection_scopes"] = list(b_scope[0])
                                if b_scope[1]:
                                    doc["chapter_scopes"] = list(b_scope[1])
                                if b_scope[2]:
                                    doc["activity_scopes"] = list(b_scope[2])
                        elif dlg_flags == 1:
                            if s2 is None and s3 is None:
                                if s1 is not None:
                                    doc["speaker_scopes"] = [f"rel:{s1}"]
                            else:
                                spks = {f"rel:{s}" for s in (s1, s2, s3) if s is not None}
                                doc["speaker_scopes"] = _finish_set(spks)
                            if role_str is not None:
                                doc["talk_role_scopes"] = [f"rel:{role_str}"]
                            if (col_id := conv_coll_get(conv_id)) is not None and (
                                r_scope := col_rel_get(col_id)
                            ) is not None:
                                doc["collection_scopes"] = [r_scope[0]]
                                if r_scope[1] is not None:
                                    doc["chapter_scopes"] = [r_scope[1]]
                                if r_scope[2]:
                                    doc["activity_scopes"] = list(r_scope[2])
                        elif dlg_flags == 2:
                            if s2 is None and s3 is None:
                                if s1 is not None:
                                    doc["speaker_scopes"] = [f"beta:{s1}"]
                            else:
                                spks = {f"beta:{s}" for s in (s1, s2, s3) if s is not None}
                                doc["speaker_scopes"] = _finish_set(spks)
                            if role_str is not None:
                                doc["talk_role_scopes"] = [f"beta:{role_str}"]
                            if (col_id := conv_coll_get(conv_id)) is not None and (
                                b_sc := col_beta_get(col_id)
                            ) is not None:
                                doc["collection_scopes"] = [b_sc[0]]
                                if b_sc[1] is not None:
                                    doc["chapter_scopes"] = [b_sc[1]]
                                if b_sc[2]:
                                    doc["activity_scopes"] = list(b_sc[2])
                        yield text, ruby_json, doc
                        continue
                    speaker_scopes: set[str] | None = None
                    talk_role_scopes: set[str] | None = None
                    collection_scopes: set[str] | None = None
                    chapter_scopes: set[str] | None = None
                    activity_scopes: set[str] | None = None
                    dlg_rows = dlg_entry if isinstance(dlg_entry, list) else (dlg_entry,)
                    for _, conv_id, s1, s2, s3, role_str, dlg_flags in dlg_rows:
                        col_id = conv_coll_get(conv_id)
                        if dlg_flags & 1:
                            if s1 is not None or s2 is not None or s3 is not None:
                                if speaker_scopes is None:
                                    speaker_scopes = set()
                                if s1 is not None:
                                    speaker_scopes.add(f"rel:{s1}")
                                if s2 is not None:
                                    speaker_scopes.add(f"rel:{s2}")
                                if s3 is not None:
                                    speaker_scopes.add(f"rel:{s3}")
                            if role_str is not None:
                                if talk_role_scopes is None:
                                    talk_role_scopes = set()
                                talk_role_scopes.add(f"rel:{role_str}")
                            if col_id is not None and (c_scope := col_rel_get(col_id)) is not None:
                                if collection_scopes is None:
                                    collection_scopes = set()
                                collection_scopes.add(c_scope[0])
                                if c_scope[1] is not None:
                                    if chapter_scopes is None:
                                        chapter_scopes = set()
                                    chapter_scopes.add(c_scope[1])
                                if c_scope[2]:
                                    if activity_scopes is None:
                                        activity_scopes = set()
                                    activity_scopes.update(c_scope[2])
                        if dlg_flags & 2:
                            if s1 is not None or s2 is not None or s3 is not None:
                                if speaker_scopes is None:
                                    speaker_scopes = set()
                                if s1 is not None:
                                    speaker_scopes.add(f"beta:{s1}")
                                if s2 is not None:
                                    speaker_scopes.add(f"beta:{s2}")
                                if s3 is not None:
                                    speaker_scopes.add(f"beta:{s3}")
                            if role_str is not None:
                                if talk_role_scopes is None:
                                    talk_role_scopes = set()
                                talk_role_scopes.add(f"beta:{role_str}")
                            if col_id is not None and (c_scope := col_beta_get(col_id)) is not None:
                                if collection_scopes is None:
                                    collection_scopes = set()
                                collection_scopes.add(c_scope[0])
                                if c_scope[1] is not None:
                                    if chapter_scopes is None:
                                        chapter_scopes = set()
                                    chapter_scopes.add(c_scope[1])
                                if c_scope[2]:
                                    if activity_scopes is None:
                                        activity_scopes = set()
                                    activity_scopes.update(c_scope[2])
                    if src_code == src_subtitle and (sub_entry := subtitle_get(doc_id)) is not None:
                        sub_cols, sub_chs, sub_acts = sub_entry
                        if sub_cols:
                            if collection_scopes is None:
                                collection_scopes = set(sub_cols)
                            else:
                                collection_scopes.update(sub_cols)
                        if sub_chs:
                            if chapter_scopes is None:
                                chapter_scopes = set(sub_chs)
                            else:
                                chapter_scopes.update(sub_chs)
                        if sub_acts:
                            if activity_scopes is None:
                                activity_scopes = set(sub_acts)
                            else:
                                activity_scopes.update(sub_acts)
                    if speaker_scopes:
                        doc["speaker_scopes"] = _finish_set(speaker_scopes)
                    if talk_role_scopes:
                        doc["talk_role_scopes"] = _finish_set(talk_role_scopes)
                    if collection_scopes:
                        doc["collection_scopes"] = _finish_set(collection_scopes)
                    if chapter_scopes:
                        doc["chapter_scopes"] = _finish_set(chapter_scopes)
                    if activity_scopes:
                        doc["activity_scopes"] = _finish_set(activity_scopes)
                    yield text, ruby_json, doc
                    continue
                if src_code == src_subtitle and (sub_entry := subtitle_get(doc_id)) is not None:
                    sub_cols, sub_chs, sub_acts = sub_entry
                    if sub_cols:
                        doc["collection_scopes"] = list(sub_cols)
                    if sub_chs:
                        doc["chapter_scopes"] = list(sub_chs)
                    if sub_acts:
                        doc["activity_scopes"] = list(sub_acts)
                yield text, ruby_json, doc
                continue

            speaker_scopes = None
            talk_role_scopes = None
            collection_scopes = None
            chapter_scopes = None
            activity_scopes = None
            if dialogue_cur is not None:
                while next_dialogue is not None and next_dialogue[0] < doc_id:
                    next_dialogue = next(dialogue_cur, None)
                while next_dialogue is not None and next_dialogue[0] == doc_id:
                    _, conv_id, s1, s2, s3, role_raw, dlg_flags = next_dialogue
                    role_str = (
                        stripped
                        if role_raw is not None and (stripped := role_raw.strip())
                        else None
                    )
                    col_id = conv_coll_get(conv_id)
                    if dlg_flags & 1:
                        if s1 is not None or s2 is not None or s3 is not None:
                            if speaker_scopes is None:
                                speaker_scopes = set()
                            if s1 is not None:
                                speaker_scopes.add(f"rel:{s1}")
                            if s2 is not None:
                                speaker_scopes.add(f"rel:{s2}")
                            if s3 is not None:
                                speaker_scopes.add(f"rel:{s3}")
                        if role_str is not None:
                            if talk_role_scopes is None:
                                talk_role_scopes = set()
                            talk_role_scopes.add(f"rel:{role_str}")
                        if col_id is not None and (c_scope := col_rel_get(col_id)) is not None:
                            if collection_scopes is None:
                                collection_scopes = set()
                            collection_scopes.add(c_scope[0])
                            if c_scope[1] is not None:
                                if chapter_scopes is None:
                                    chapter_scopes = set()
                                chapter_scopes.add(c_scope[1])
                            if c_scope[2]:
                                if activity_scopes is None:
                                    activity_scopes = set()
                                activity_scopes.update(c_scope[2])
                    if dlg_flags & 2:
                        if s1 is not None or s2 is not None or s3 is not None:
                            if speaker_scopes is None:
                                speaker_scopes = set()
                            if s1 is not None:
                                speaker_scopes.add(f"beta:{s1}")
                            if s2 is not None:
                                speaker_scopes.add(f"beta:{s2}")
                            if s3 is not None:
                                speaker_scopes.add(f"beta:{s3}")
                        if role_str is not None:
                            if talk_role_scopes is None:
                                talk_role_scopes = set()
                            talk_role_scopes.add(f"beta:{role_str}")
                        if col_id is not None and (c_scope := col_beta_get(col_id)) is not None:
                            if collection_scopes is None:
                                collection_scopes = set()
                            collection_scopes.add(c_scope[0])
                            if c_scope[1] is not None:
                                if chapter_scopes is None:
                                    chapter_scopes = set()
                                chapter_scopes.add(c_scope[1])
                            if c_scope[2]:
                                if activity_scopes is None:
                                    activity_scopes = set()
                                activity_scopes.update(c_scope[2])
                    next_dialogue = next(dialogue_cur, None)

            if src_code == src_subtitle and (sub_entry := subtitle_get(doc_id)) is not None:
                sub_cols, sub_chs, sub_acts = sub_entry
                if sub_cols:
                    if collection_scopes is None:
                        collection_scopes = set(sub_cols)
                    else:
                        collection_scopes.update(sub_cols)
                if sub_chs:
                    if chapter_scopes is None:
                        chapter_scopes = set(sub_chs)
                    else:
                        chapter_scopes.update(sub_chs)
                if sub_acts:
                    if activity_scopes is None:
                        activity_scopes = set(sub_acts)
                    else:
                        activity_scopes.update(sub_acts)

            if speaker_scopes:
                doc["speaker_scopes"] = _finish_set(speaker_scopes)
            if talk_role_scopes:
                doc["talk_role_scopes"] = _finish_set(talk_role_scopes)
            if collection_scopes:
                doc["collection_scopes"] = _finish_set(collection_scopes)
            if chapter_scopes:
                doc["chapter_scopes"] = _finish_set(chapter_scopes)
            if activity_scopes:
                doc["activity_scopes"] = _finish_set(activity_scopes)
            yield text, ruby_json, doc


def _iter_doc_payloads_range(
    conn: sqlite3.Connection,
    locale: Locale,
    doc_id_range: tuple[int, int],
    *,
    alpha_ranks: memoryview | Mapping[int, int] | None,
    alpha_base_id: int,
    meta: _SharedIndexMetadata,
    dialogue_bucket_path: Path | None = None,
    dialogue_preloaded: bool = False,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    dialogue_by_doc: dict[int, _DialogueRow | list[_DialogueRow]] | None = None
    dialogue_cur: sqlite3.Cursor | None = None
    if dialogue_preloaded:
        if dialogue_bucket_path is not None:
            dialogue_by_doc = _load_dialogue_bucket_map(dialogue_bucket_path)
    elif meta.has_dialogue:
        doc_col = "doc_id_chs" if locale == "CHS" else "doc_id_en"
        dialogue_cur = conn.execute(
            f"""SELECT {doc_col}, conversation_id, speaker_id, override_speaker_id,
                       title_speaker_id, talk_role_id, (in_rel | (in_beta << 1))
                FROM dialogue_lines WHERE {doc_col} >= ? AND {doc_col} < ?
                ORDER BY {doc_col} ASC""",
            doc_id_range,
        )

    params = (*doc_id_range, bm.LOCALE_TO_CODE[locale])
    doc_cur = conn.execute(
        """SELECT doc_id, text, ruby_json, value_first_seen_code,
                  text_source | (in_latest_rel << 2) | (in_latest_beta << 3) | (has_rel << 4)
           FROM distinct_texts
           WHERE doc_id >= ? AND doc_id < ? AND locale = ? ORDER BY doc_id ASC""",
        params,
    )
    rec_cur = conn.execute(
        f"""SELECT doc_id,
                   (pair_first_seen_code << 9) | in_latest_rel | (in_latest_beta << 1)
                   | (has_rel << 2) | (ref_kind_rel << 3) | (ref_kind_beta << 6),
                   CASE WHEN ref_kind_rel = {bm.REF_KIND_EXCEL}
                             OR ref_kind_beta = {bm.REF_KIND_EXCEL}
                        THEN text_key END
            FROM text_records
            WHERE doc_id >= ? AND doc_id < ? AND locale = ? ORDER BY doc_id ASC""",
        params,
    )
    doc_batches = cast(
        "Iterator[Sequence[_DocStreamRow]]",
        iter(lambda: doc_cur.fetchmany(_FETCH_BATCH_SIZE), []),
    )
    rec_batches = cast(
        "Iterator[Sequence[_RecStreamRow]]",
        iter(lambda: rec_cur.fetchmany(_FETCH_BATCH_SIZE), []),
    )
    yield from _iter_doc_payloads_from_batches(
        locale,
        doc_batches,
        rec_batches,
        alpha_ranks=alpha_ranks,
        alpha_base_id=alpha_base_id,
        meta=meta,
        dialogue_by_doc=dialogue_by_doc,
        dialogue_cur=dialogue_cur,
    )


def _load_or_cache_meta(shared_meta_path: Path) -> _SharedIndexMetadata:
    cache_key = str(shared_meta_path)
    if (meta := _worker_meta_cache.get(cache_key)) is None:
        meta = _META_DECODER.decode(shared_meta_path.read_bytes())
        _worker_meta_cache.clear()
        _worker_meta_cache[cache_key] = meta
    return meta


def _map_alpha_ranks(
    stack: contextlib.ExitStack,
    alpha_ranks_file: Path | None,
    alpha_ranks_map: Mapping[int, int] | None,
) -> memoryview | Mapping[int, int] | None:
    if alpha_ranks_file is not None and alpha_ranks_file.stat().st_size > 0:
        with alpha_ranks_file.open("rb") as fh:
            mapped = stack.enter_context(mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ))
        ranks_view = memoryview(mapped).cast("I")
        stack.callback(ranks_view.release)
        return ranks_view
    return alpha_ranks_map


def _iter_binary_rec_batches(
    raw_u64: bytes, ex_list: list[tuple[int, str]]
) -> Iterator[Sequence[_RecStreamRow]]:
    if not raw_u64:
        return
    mv = memoryview(raw_u64).cast("Q")
    try:
        n_rows = len(mv) >> 1
        ex_len = len(ex_list)
        ex_pos = 0
        next_ex_idx = ex_list[0][0] if ex_len else -1
        batch_size = _FETCH_BATCH_SIZE
        for start in range(0, n_rows, batch_size):
            end = min(n_rows, start + batch_size)
            batch: list[_RecStreamRow] = []
            append = batch.append
            for row_idx in range(start, end):
                base = row_idx << 1
                if row_idx == next_ex_idx:
                    ek: str | None = ex_list[ex_pos][1]
                    ex_pos += 1
                    next_ex_idx = ex_list[ex_pos][0] if ex_pos < ex_len else -1
                else:
                    ek = None
                append((mv[base], mv[base + 1], ek))
            yield batch
    finally:
        mv.release()


def iter_mem_shard_payloads(
    docs_path: Path,
    recs_path: Path,
    locale: Locale,
    *,
    alpha_source: tuple[Path | None, int, Mapping[int, int] | None] = (None, 0, None),
    shared_meta_path: Path,
    dialogue_bucket_path: Path | None = None,
    unlink_inputs: bool = True,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    alpha_ranks_file, alpha_base_id, alpha_ranks_map = alpha_source
    with contextlib.ExitStack() as stack:
        meta = _load_or_cache_meta(shared_meta_path)
        alpha_ranks = _map_alpha_ranks(stack, alpha_ranks_file, alpha_ranks_map)
        dialogue_by_doc = (
            _load_dialogue_bucket_map(dialogue_bucket_path, unlink=unlink_inputs)
            if dialogue_bucket_path is not None
            else None
        )
        try:
            doc_rows = _MEM_DOCS_DECODER.decode(docs_path.read_bytes())
        finally:
            if unlink_inputs:
                docs_path.unlink(missing_ok=True)
        try:
            raw_u64, ex_list = _MEM_RECS_BIN_DECODER.decode(recs_path.read_bytes())
        finally:
            if unlink_inputs:
                recs_path.unlink(missing_ok=True)
        doc_batches: Iterator[Sequence[_DocStreamRow]] = iter((doc_rows,)) if doc_rows else iter(())
        rec_batches = _iter_binary_rec_batches(raw_u64, ex_list)
        yield from _iter_doc_payloads_from_batches(
            locale,
            doc_batches,
            rec_batches,
            alpha_ranks=alpha_ranks,
            alpha_base_id=alpha_base_id,
            meta=meta,
            dialogue_by_doc=dialogue_by_doc,
        )


def iter_doc_payloads(
    sqlite_path: Path,
    locale: Locale,
    *,
    doc_id_range: tuple[int, int] | None = None,
    alpha_source: tuple[Path | None, int, Mapping[int, int] | None] = (None, 0, None),
    shared_meta_path: Path | None = None,
    dialogue_bucket_path: Path | None = None,
    dialogue_preloaded: bool = False,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    resolved = Path(sqlite_path).resolve()
    alpha_ranks_file, alpha_base_id, alpha_ranks_map = alpha_source
    with contextlib.ExitStack() as stack:
        conn = stack.enter_context(closing(_open_conn(resolved)))
        alpha_ranks: memoryview | Mapping[int, int] | None = alpha_ranks_map
        if doc_id_range is None:
            items_map, bounds_map = _scan_alpha_items(
                conn, "locale = ?", (bm.LOCALE_TO_CODE[locale],)
            )
            if (loc_bounds := bounds_map[locale]) is None:
                return
            alpha_ranks = {
                doc_id: rank for rank, (_, _, doc_id) in enumerate(items_map[locale], start=1)
            }
            doc_id_range = (loc_bounds[0], loc_bounds[1] + 1)
            meta = _load_shared_metadata(conn)
        else:
            if shared_meta_path is not None:
                meta = _load_or_cache_meta(shared_meta_path)
            else:
                cache_key = str(resolved)
                if (meta := _worker_meta_cache.get(cache_key)) is None:
                    meta = _load_shared_metadata(conn)
                    _worker_meta_cache.clear()
                    _worker_meta_cache[cache_key] = meta
            alpha_ranks = _map_alpha_ranks(stack, alpha_ranks_file, alpha_ranks_map)
        yield from _iter_doc_payloads_range(
            conn,
            locale,
            doc_id_range,
            alpha_ranks=alpha_ranks,
            alpha_base_id=alpha_base_id,
            meta=meta,
            dialogue_bucket_path=dialogue_bucket_path,
            dialogue_preloaded=dialogue_preloaded,
        )
