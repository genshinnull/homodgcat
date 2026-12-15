from __future__ import annotations

import contextlib
import mmap
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import load_primary_activity_maps, open_readonly_sqlite
from homodgcat.core.codec import encode_msgpack
from homodgcat.core.tokenize import chs_alpha_sort_key, normalize_for_search
from homodgcat.core.types import CHANNELS, TEXT_SOURCE_RANK, Channel, Locale

_REF_KIND_RANK_MAP = {bm.REF_KIND_DIALOGUE: 0, bm.REF_KIND_EXCEL: 1, bm.REF_KIND_NONE: 2}
_CHS_ALPHA_PREFIX_LEN = 32
_EN_ALPHA_PREFIX_LEN = 80
_U32_MAX = 0xFFFFFFFF
_U24_MASK = 0xFFFFFF
_SQLITE_MMAP_BYTES = 536_870_912
_SQLITE_CACHE_KB = -65_536


@dataclass(slots=True, kw_only=True)
class _SharedIndexMetadata:
    changelog_scopes: dict[Locale, dict[int, list[str]]]
    excel_file_names: dict[int, str]
    excel_refs_by_key: dict[str, int | list[int]]
    has_dialogue: bool
    conversation_collection: dict[int, str]
    collection_chapter: dict[Channel, dict[str, int]]
    collection_activities: dict[Channel, dict[str, set[int]]]
    subtitle_refs: dict[Locale, dict[int, list[tuple[Channel, str, int | None]]]]


_worker_meta_cache: dict[str, _SharedIndexMetadata] = {}


def _pack_browse_key(
    first_seen: int, src_rank: int, ref_rank: int, doc_id: int, *, newest: bool
) -> int:
    packed_src = 3 - src_rank if newest else src_rank
    packed_ref = 3 - ref_rank if newest else ref_rank
    packed_doc_id = (_U32_MAX - (doc_id & _U32_MAX)) if newest else (doc_id & _U32_MAX)
    return (
        ((first_seen & _U24_MASK) << 36) | (packed_src << 34) | (packed_ref << 32) | packed_doc_id
    )


def _scan_alpha_items(
    conn: sqlite3.Connection, where_sql: str, params: tuple[int | str, ...]
) -> tuple[dict[Locale, list[tuple[str, str, int]]], dict[Locale, tuple[int, int, int] | None]]:
    items: dict[Locale, list[tuple[str, str, int]]] = {"CHS": [], "EN": []}
    bounds: dict[Locale, list[int] | None] = {"CHS": None, "EN": None}
    append_chs = items["CHS"].append
    append_en = items["EN"].append
    for doc_id_raw, locale_raw, text_raw in conn.execute(
        f"SELECT doc_id, locale, text FROM distinct_texts WHERE {where_sql} ORDER BY doc_id",
        params,
    ):
        doc_id = int(doc_id_raw)
        locale: Locale = "CHS" if int(locale_raw) == bm.LOCALE_CHS else "EN"
        if (loc_bounds := bounds[locale]) is None:
            bounds[locale] = [doc_id, doc_id, 1]
        else:
            loc_bounds[1], loc_bounds[2] = doc_id, loc_bounds[2] + 1
        if not (text := str(text_raw)).strip():
            continue
        if locale == "CHS":
            key = chs_alpha_sort_key(text[: _CHS_ALPHA_PREFIX_LEN * 2], _CHS_ALPHA_PREFIX_LEN)
            append_chs((key, text[:_CHS_ALPHA_PREFIX_LEN], doc_id))
        else:
            key = normalize_for_search(text[: _EN_ALPHA_PREFIX_LEN + 16])
            append_en((key, text[:_EN_ALPHA_PREFIX_LEN], doc_id))
    items["CHS"].sort()
    items["EN"].sort()
    return items, {
        loc: (loc_bounds[0], loc_bounds[1], loc_bounds[2])
        if (loc_bounds := bounds[loc]) is not None
        else None
        for loc in ("CHS", "EN")
    }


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


def _load_shared_metadata(conn: sqlite3.Connection) -> _SharedIndexMetadata:
    per_locale: dict[Locale, dict[int, set[str]]] = {
        "CHS": defaultdict(set),
        "EN": defaultdict(set),
    }
    for locale_raw, channel_raw, kind_raw, old_id, new_id in conn.execute(
        "SELECT DISTINCT locale, channel, change_kind, old_doc_id, new_doc_id "
        "FROM changelog_entries"
    ):
        target = per_locale[bm.CODE_TO_LOCALE[int(locale_raw)]]
        channel, kind = str(channel_raw).lower(), str(kind_raw)
        target[int(new_id)].add(f"{channel}:{kind}")
        if kind == "modified" and old_id is not None:
            target[int(old_id)].add(f"{channel}:modified_old")

    excel_names = {
        int(file_id): str(filename)
        for file_id, filename in conn.execute("SELECT file_id, filename FROM excel_files")
    }
    excel_refs: dict[str, int | list[int]] = {}
    if excel_names:
        for text_key, file_id, in_rel, in_beta in conn.execute(
            "SELECT text_key, file_id, in_rel, in_beta FROM text_excel_refs"
        ):
            packed = (int(file_id) << 2) | (2 if in_rel else 0) | (1 if in_beta else 0)
            key_str = str(text_key)
            if (existing := excel_refs.get(key_str)) is None:
                excel_refs[key_str] = packed
            elif isinstance(existing, int):
                excel_refs[key_str] = [existing, packed]
            else:
                existing.append(packed)

    conversation_collection: dict[int, str] = {}
    collection_chapter: dict[Channel, dict[str, int]] = {"REL": {}, "BETA": {}}
    collection_activities: dict[Channel, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
    subtitle_refs: dict[Locale, dict[int, list[tuple[Channel, str, int | None]]]] = {
        "CHS": defaultdict(list),
        "EN": defaultdict(list),
    }
    has_dialogue = (
        conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None
        or conn.execute("SELECT 1 FROM quest_subtitles LIMIT 1").fetchone() is not None
    )
    if has_dialogue:
        conversation_collection = {
            int(conv_id): str(collection_id)
            for conv_id, collection_id in conn.execute(
                "SELECT conversation_id, collection_id FROM conversations"
            )
        }
        for raw_ch, collection_id, chapter_id in conn.execute(
            "SELECT channel, collection_id, chapter_id FROM quests WHERE chapter_id IS NOT NULL"
        ):
            ch: Channel = "BETA" if str(raw_ch) == "BETA" else "REL"
            collection_chapter[ch][str(collection_id)] = int(chapter_id)
        for ch in CHANNELS:
            collection_activities[ch], _ = load_primary_activity_maps(conn, ch)
        for raw_ch, col_id, ch_id, doc_chs, doc_en in conn.execute(
            "SELECT qs.channel, q.collection_id, q.chapter_id, qs.doc_id_chs, qs.doc_id_en "
            "FROM quest_subtitles qs "
            "JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id"
        ):
            ch = "BETA" if str(raw_ch) == "BETA" else "REL"
            ref: tuple[Channel, str, int | None] = (
                ch,
                str(col_id),
                int(ch_id) if ch_id is not None else None,
            )
            if doc_chs is not None:
                subtitle_refs["CHS"][int(doc_chs)].append(ref)
            if doc_en is not None:
                subtitle_refs["EN"][int(doc_en)].append(ref)

    return _SharedIndexMetadata(
        changelog_scopes={
            loc: {doc_id: sorted(vals) for doc_id, vals in scopes.items()}
            for loc, scopes in per_locale.items()
        },
        excel_file_names=excel_names,
        excel_refs_by_key=excel_refs,
        has_dialogue=has_dialogue,
        conversation_collection=conversation_collection,
        collection_chapter=collection_chapter,
        collection_activities=collection_activities,
        subtitle_refs={loc: dict(refs) for loc, refs in subtitle_refs.items()},
    )


def _finish_set[T: (int, str)](vals: set[T]) -> list[T]:
    return sorted(vals) if len(vals) > 1 else list(vals)


def _iter_doc_payloads_range(
    conn: sqlite3.Connection,
    locale: Locale,
    doc_id_range: tuple[int, int],
    *,
    alpha_ranks: memoryview | Mapping[int, int] | None,
    alpha_base_id: int,
    meta: _SharedIndexMetadata,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    dialogue_cur = (
        conn.execute(
            f"""SELECT {doc_col}, conversation_id, speaker_id, override_speaker_id,
                       title_speaker_id, talk_role_id, in_rel, in_beta
                FROM dialogue_lines WHERE {doc_col} >= ? AND {doc_col} < ?
                ORDER BY {doc_col} ASC""",
            doc_id_range,
        )
        if meta.has_dialogue and (doc_col := "doc_id_chs" if locale == "CHS" else "doc_id_en")
        else None
    )
    next_dialogue = next(dialogue_cur, None) if dialogue_cur is not None else None
    params = (*doc_id_range, bm.LOCALE_TO_CODE[locale])
    doc_cur = conn.execute(
        """SELECT doc_id, text_source, text, ruby_json, value_first_seen_code,
                  in_latest_rel, in_latest_beta, has_rel FROM distinct_texts
           WHERE doc_id >= ? AND doc_id < ? AND locale = ? ORDER BY doc_id ASC""",
        params,
    )
    rec_cur = conn.execute(
        """SELECT doc_id, text_key, pair_first_seen_code, in_latest_rel, in_latest_beta,
                  has_rel, ref_kind_rel, ref_kind_beta FROM text_records
           WHERE doc_id >= ? AND doc_id < ? AND locale = ? ORDER BY doc_id ASC""",
        params,
    )
    next_rec = next(rec_cur, None)
    changelog_get = meta.changelog_scopes[locale].get
    excel_names = meta.excel_file_names
    excel_refs_get = meta.excel_refs_by_key.get

    for (
        doc_id_raw,
        src_raw,
        text_raw,
        ruby_raw,
        first_seen_raw,
        in_rel_flag,
        in_beta_flag,
        has_rel_flag,
    ) in doc_cur:
        if not (text := str(text_raw)).strip():
            continue
        doc_id, value_first_seen_code = int(doc_id_raw), int(first_seen_raw)
        text_source = bm.CODE_TO_TEXT_SOURCE[int(src_raw)]
        int_sets: dict[str, set[int]] = defaultdict(set)
        str_sets: dict[str, set[str]] = defaultdict(set)
        best_ranks = [3, 3]

        while next_rec is not None and next_rec[0] < doc_id:
            next_rec = next(rec_cur, None)

        is_textmap = text_source == "TextMap"
        while next_rec is not None and next_rec[0] == doc_id:
            (
                _,
                text_key_raw,
                pair_code_raw,
                rec_rel,
                rec_beta,
                rec_has_rel,
                rk_rel_raw,
                rk_beta_raw,
            ) = next_rec
            pair_code = int(pair_code_raw)
            int_sets["pair_first_seen_codes_all"].add(pair_code)
            if rec_has_rel:
                int_sets["pair_first_seen_codes_rel"].add(pair_code)
            if rec_rel:
                int_sets["pair_first_seen_codes_latest_rel"].add(pair_code)
            if rec_beta:
                int_sets["pair_first_seen_codes_latest_beta"].add(pair_code)
            if is_textmap:
                rk_rel_code, rk_beta_code = int(rk_rel_raw), int(rk_beta_raw)
                for idx, prefix, code in ((0, "rel", rk_rel_code), (1, "beta", rk_beta_code)):
                    if (ref_kind := bm.CODE_TO_REF_KIND.get(code)) is not None:
                        str_sets["ref_scopes"].add(f"{prefix}:{ref_kind}")
                        best_ranks[idx] = min(best_ranks[idx], _REF_KIND_RANK_MAP.get(code, 3))
                if (
                    bm.REF_KIND_EXCEL in (rk_rel_code, rk_beta_code)
                    and (packed_refs := excel_refs_get(str(text_key_raw))) is not None
                ):
                    excel_scope_set = str_sets["excel_scopes"]
                    for packed in (packed_refs,) if isinstance(packed_refs, int) else packed_refs:
                        filename = excel_names[packed >> 2]
                        if rk_rel_code == bm.REF_KIND_EXCEL and (packed & 2):
                            excel_scope_set.add(f"rel:{filename}")
                        if rk_beta_code == bm.REF_KIND_EXCEL and (packed & 1):
                            excel_scope_set.add(f"beta:{filename}")
            next_rec = next(rec_cur, None)

        if dialogue_cur is not None:
            while next_dialogue is not None and next_dialogue[0] < doc_id:
                next_dialogue = next(dialogue_cur, None)
            while next_dialogue is not None and next_dialogue[0] == doc_id:
                speaker_ids = tuple(
                    speaker_id for speaker_id in next_dialogue[2:5] if speaker_id is not None
                )
                role_str = (
                    stripped
                    if next_dialogue[5] is not None and (stripped := str(next_dialogue[5]).strip())
                    else None
                )
                collection_id = meta.conversation_collection.get(next_dialogue[1])
                channel_flags: tuple[tuple[Channel, str, object], ...] = (
                    ("REL", "rel", next_dialogue[6]),
                    ("BETA", "beta", next_dialogue[7]),
                )
                for channel, prefix, active in channel_flags:
                    if not active:
                        continue
                    if speaker_ids:
                        str_sets["speaker_scopes"].update(
                            f"{prefix}:{speaker_id}" for speaker_id in speaker_ids
                        )
                    if role_str is not None:
                        str_sets["talk_role_scopes"].add(f"{prefix}:{role_str}")
                    if collection_id is not None:
                        str_sets["collection_scopes"].add(f"{prefix}:{collection_id}")
                        if (
                            chapter_id := meta.collection_chapter[channel].get(collection_id)
                        ) is not None:
                            str_sets["chapter_scopes"].add(f"{prefix}:{chapter_id}")
                        if act_ids := meta.collection_activities[channel].get(collection_id):
                            str_sets["activity_scopes"].update(
                                f"{prefix}:{activity_id}" for activity_id in act_ids
                            )
                next_dialogue = next(dialogue_cur, None)
        if text_source == "Subtitle" and (sub_refs := meta.subtitle_refs[locale].get(doc_id)):
            for channel, collection_id, chapter_id in sub_refs:
                prefix = "beta" if channel == "BETA" else "rel"
                str_sets["collection_scopes"].add(f"{prefix}:{collection_id}")
                if chapter_id is not None:
                    str_sets["chapter_scopes"].add(f"{prefix}:{chapter_id}")
                if act_ids := meta.collection_activities[channel].get(collection_id):
                    str_sets["activity_scopes"].update(
                        f"{prefix}:{activity_id}" for activity_id in act_ids
                    )

        src_rank = TEXT_SOURCE_RANK[text_source]
        ref_rank = 0 if not is_textmap else (best_ranks[0] if best_ranks[0] < 3 else best_ranks[1])
        if isinstance(alpha_ranks, memoryview):
            rank_idx = doc_id - alpha_base_id
            alpha_rank = int(alpha_ranks[rank_idx]) if 0 <= rank_idx < len(alpha_ranks) else 0
        else:
            alpha_rank = alpha_ranks.get(doc_id, 0) if isinstance(alpha_ranks, Mapping) else 0

        doc: dict[str, object] = {
            "doc_id": doc_id,
            "browse_newest_key": _pack_browse_key(
                value_first_seen_code, src_rank, ref_rank, doc_id, newest=True
            ),
            "browse_oldest_key": _pack_browse_key(
                value_first_seen_code, src_rank, ref_rank, doc_id, newest=False
            ),
            "alpha_rank": alpha_rank,
            "length_sort_key": (min(len(text), _U32_MAX) << 32) | (doc_id & _U32_MAX),
            "text_source": text_source,
            "value_first_seen_code": value_first_seen_code,
        }
        if scopes := [
            name
            for name, active in (
                ("latest_rel", in_rel_flag),
                ("latest_beta", in_beta_flag),
                ("has_rel", has_rel_flag),
            )
            if active
        ]:
            doc["scopes"] = scopes
        if changelog_scopes := changelog_get(doc_id):
            doc["changelog_scopes"] = changelog_scopes
        doc.update({key: _finish_set(vals) for key, vals in int_sets.items() if vals})
        doc.update({key: _finish_set(vals) for key, vals in str_sets.items() if vals})
        yield text, str(ruby_raw), doc


def iter_doc_payloads(
    sqlite_path: Path,
    locale: Locale,
    *,
    doc_id_range: tuple[int, int] | None = None,
    alpha_source: tuple[Path | None, int, Mapping[int, int] | None] = (None, 0, None),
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
            cache_key = str(resolved)
            if (meta := _worker_meta_cache.get(cache_key)) is None:
                meta = _load_shared_metadata(conn)
                _worker_meta_cache.clear()
                _worker_meta_cache[cache_key] = meta
            if alpha_ranks_file is not None and alpha_ranks_file.stat().st_size > 0:
                with alpha_ranks_file.open("rb") as fh:
                    mapped = stack.enter_context(mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ))
                ranks_view = memoryview(mapped).cast("I")
                stack.callback(ranks_view.release)
                alpha_ranks = ranks_view
        yield from _iter_doc_payloads_range(
            conn,
            locale,
            doc_id_range,
            alpha_ranks=alpha_ranks,
            alpha_base_id=alpha_base_id,
            meta=meta,
        )
