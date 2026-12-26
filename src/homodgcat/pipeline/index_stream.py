from __future__ import annotations

import contextlib
import itertools
import mmap
import sqlite3
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from operator import attrgetter, itemgetter
from pathlib import Path
from typing import Final, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import load_primary_activity_maps, open_readonly_sqlite
from homodgcat.core.codec import encode_msgpack
from homodgcat.core.tokenize import chs_alpha_sort_key
from homodgcat.core.types import CHANNELS, LOCALES, TEXT_SOURCE_RANK, Channel, Locale
from homodgcat.pipeline import sqlite_writer as sw

_CHS_ALPHA_PREFIX_LEN: Final = 32
_EN_ALPHA_PREFIX_LEN: Final = 80
_U32_MAX: Final = 0xFFFFFFFF
_U24_MASK: Final = 0xFFFFFF
_SQLITE_MMAP_BYTES: Final = 536_870_912
_SQLITE_CACHE_KB: Final = -65_536
_FETCH_BATCH_SIZE: Final = 8192

type _DialogueRow = tuple[int, int, int | None, int | None, int | None, str | None, int]
type _ScopeTriple = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
type _DocStreamRow = tuple[int, str, str, int, int]
type _RecStreamRow = tuple[int, int, str | None]
type _DialogueSqlRow = tuple[
    int | None, int | None, int, int | None, int | None, int | None, str | None, int
]
type _SubtitleSqlRow = tuple[Channel, str, int | None, int | None, int | None]

_RK_BIT: Final[tuple[int, ...]] = tuple(
    1
    if c == bm.REF_KIND_DIALOGUE
    else 2
    if c == bm.REF_KIND_EXCEL
    else 4
    if c == bm.REF_KIND_NONE
    else 0
    for c in range(8)
)
_CODE_TO_SRC_NAME: Final[tuple[str, ...]] = tuple(bm.CODE_TO_TEXT_SOURCE[i] for i in range(3))
_CODE_TO_SRC_RANK: Final[tuple[int, ...]] = tuple(
    TEXT_SOURCE_RANK[bm.CODE_TO_TEXT_SOURCE[i]] for i in range(3)
)
_SCOPES_BY_FLAGS: Final[tuple[tuple[str, ...], ...]] = tuple(
    tuple(n for b, n in ((1, "latest_rel"), (2, "latest_beta"), (4, "has_rel")) if m & b)
    for m in range(8)
)
_FLAG_PREFIXES: Final[tuple[tuple[str, ...], ...]] = ((), ("rel",), ("beta",), ("beta", "rel"))


def _build_ref_table() -> tuple[tuple[tuple[str, ...], int], ...]:
    defs = (
        (_RK_BIT[bm.REF_KIND_DIALOGUE], bm.CODE_TO_REF_KIND[bm.REF_KIND_DIALOGUE], 0),
        (_RK_BIT[bm.REF_KIND_EXCEL], bm.CODE_TO_REF_KIND[bm.REF_KIND_EXCEL], 1),
        (_RK_BIT[bm.REF_KIND_NONE], bm.CODE_TO_REF_KIND[bm.REF_KIND_NONE], 2),
    )
    table: list[tuple[tuple[str, ...], int]] = []
    for rb in range(8):
        for bb in range(8):
            scopes: list[str] = []
            br = bbt = 3
            for bit, label, rank in defs:
                if rb & bit:
                    scopes.append(f"rel:{label}")
                    br = min(br, rank)
                if bb & bit:
                    scopes.append(f"beta:{label}")
                    bbt = min(bbt, rank)
            scopes.sort()
            table.append((tuple(scopes), br if br < 3 else bbt))
    return tuple(table)


_REF_TABLE: Final = _build_ref_table()


class _SharedIndexMetadata(msgspec.Struct, kw_only=True, gc=False):
    changelog_scopes: dict[Locale, dict[int, list[str]]]
    excel_names: dict[int, str]
    excel_refs_by_key: dict[str, int | list[int]]
    has_dialogue: bool
    conversation_collection: dict[int, str]
    collection_scopes: dict[int, dict[str, _ScopeTriple]]
    subtitle_scopes: dict[Locale, dict[int, _ScopeTriple]]


_META_DECODER: Final = msgspec.msgpack.Decoder(_SharedIndexMetadata)
_DLG_BUCKET_DECODER: Final = msgspec.msgpack.Decoder(list[_DialogueRow])
_MEM_DOCS_DECODER: Final = msgspec.msgpack.Decoder(list[_DocStreamRow])
_MEM_RECS_BIN_DECODER: Final = msgspec.msgpack.Decoder(tuple[bytes, list[tuple[int, str]]])
_EMPTY_MSGPACK_LIST: Final = encode_msgpack([])
_DOC_TEXT_GETTER: Final = itemgetter(0, 1)
_worker_meta_cache: dict[str, _SharedIndexMetadata] = {}


def _build_alpha_items(
    pairs: Iterable[tuple[int, str]], locale: Locale
) -> list[tuple[str, str, int]]:
    items: list[tuple[str, str, int]] = []
    append = items.append
    if locale == "CHS":
        cut = _CHS_ALPHA_PREFIX_LEN * 2
        for did, text in pairs:
            if text and (not text[0].isspace() or text.strip()):
                append(
                    (
                        chs_alpha_sort_key(text[:cut], _CHS_ALPHA_PREFIX_LEN),
                        text[:_CHS_ALPHA_PREFIX_LEN],
                        did,
                    )
                )
    else:
        cut = _EN_ALPHA_PREFIX_LEN + 16
        is_norm, norm = unicodedata.is_normalized, unicodedata.normalize
        for did, text in pairs:
            if text and (not text[0].isspace() or text.strip()):
                p = text[:cut]
                key = p.lower() if p.isascii() or is_norm("NFKC", p) else norm("NFKC", p).lower()
                append((key, text[:_EN_ALPHA_PREFIX_LEN], did))
    items.sort()
    return items


def _scan_alpha_items(
    conn: sqlite3.Connection, where_sql: str, params: tuple[int | str, ...]
) -> tuple[dict[Locale, list[tuple[str, str, int]]], dict[Locale, tuple[int, int, int] | None]]:
    pairs: dict[Locale, list[tuple[int, str]]] = {"CHS": [], "EN": []}
    chs_p, en_p, loc_chs = pairs["CHS"], pairs["EN"], bm.LOCALE_CHS
    cur = conn.execute(
        f"SELECT doc_id, locale, text FROM distinct_texts WHERE {where_sql} ORDER BY doc_id", params
    )
    while batch := cur.fetchmany(_FETCH_BATCH_SIZE):
        for did, lc, text in batch:
            (chs_p if lc == loc_chs else en_p).append((did, text))
    return (
        {loc: _build_alpha_items(p, loc) if p else [] for loc, p in pairs.items()},
        {loc: (p[0][0], p[-1][0], len(p)) if p else None for loc, p in pairs.items()},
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
    by_loc: dict[Locale, list[bm.DistinctTextRow]] = {"CHS": [], "EN": []}
    prev: dict[Locale, int] = {"CHS": -1, "EN": -1}
    ordered: dict[Locale, bool] = {"CHS": True, "EN": True}
    for row in distinct_texts:
        if (loc := row.locale) not in by_loc:
            raise sw.check_locale_source_error("distinct_texts", loc, row.text_source)
        if row.doc_id < prev[loc]:
            ordered[loc] = False
        prev[loc] = row.doc_id
        by_loc[loc].append(row)
    for loc, rows in by_loc.items():
        if not ordered[loc]:
            rows.sort(key=attrgetter("doc_id"))
    return by_loc


def split_slice_bounds(
    total: int, num_shards: int, *, starters: bool = False
) -> list[tuple[int, int]]:
    if total <= 0:
        return []
    if starters and total > 80_000 and num_shards > 5:
        cuts = (0, 6_000, 18_000, 38_000, 68_000)
        rem, rem_s = total - cuts[-1], max(1, min(num_shards - 4, total - cuts[-1]))
        step = (rem + rem_s - 1) // rem_s
        return [
            *itertools.pairwise(cuts),
            *((c, min(total, c + step)) for c in range(cuts[-1], total, step)),
        ]
    shards = max(1, min(num_shards, total))
    step = (total + shards - 1) // shards
    return [(c, min(total, c + step)) for c in range(0, total, step)]


def write_locale_doc_shard(rows: Sequence[bm.DistinctTextRow], out_path: Path) -> tuple[int, int]:
    src_get = bm.TEXT_SOURCE_TO_CODE.get
    packed: list[_DocStreamRow] = []
    for r in rows:
        if (src := src_get(r.text_source)) is None:
            raise sw.check_locale_source_error("distinct_texts", r.locale, r.text_source)
        if r.text and (not r.text[0].isspace() or r.text.strip()):
            flags = (
                src
                | (4 if r.in_latest_rel else 0)
                | (8 if r.in_latest_beta else 0)
                | (16 if r.has_rel else 0)
            )
            packed.append((r.doc_id, r.text, r.ruby_json, r.value_first_seen_code, flags))
    out_path.write_bytes(encode_msgpack(packed) if packed else _EMPTY_MSGPACK_LIST)
    return rows[0].doc_id, rows[-1].doc_id + 1


def compute_alpha_key_from_mem_shard(shard_path: Path, locale: Locale) -> bytes:
    rows = _MEM_DOCS_DECODER.decode(shard_path.read_bytes())
    return encode_msgpack(_build_alpha_items(map(_DOC_TEXT_GETTER, rows), locale))


def write_alpha_key_part_from_mem_shard(shard_path: Path, locale: Locale, out_path: Path) -> Path:
    out_path.write_bytes(compute_alpha_key_from_mem_shard(shard_path, locale))
    return out_path


def _build_shared_metadata(
    *,
    changelog_rows: Iterable[tuple[bool, bool, str, int | None, int]],
    excel_files: Iterable[tuple[int, str]],
    excel_refs: Iterable[tuple[str, int, int, int]],
    has_dialogue: bool,
    conversation_collection: dict[int, str],
    collection_chapter: Mapping[Channel, Mapping[str, int]],
    collection_activities: Mapping[Channel, Mapping[str, set[int]]],
    subtitle_rows: Iterable[tuple[Channel, str, int | None, int | None, int | None]],
) -> _SharedIndexMetadata:
    cl_sets: dict[Locale, dict[int, set[str]]] = {"CHS": defaultdict(set), "EN": defaultdict(set)}
    for is_chs, is_beta, kind, old_id, new_id in changelog_rows:
        tgt, pfx = cl_sets["CHS" if is_chs else "EN"], "beta" if is_beta else "rel"
        tgt[new_id].add(f"{pfx}:{kind}")
        if kind == "modified" and old_id is not None:
            tgt[old_id].add(f"{pfx}:modified_old")

    excel_names = dict(excel_files)
    excel_ref_map: dict[str, int | list[int]] = {}
    if excel_names:
        get_ref = excel_ref_map.get
        for tk, fid, in_rel, in_beta in excel_refs:
            packed = (fid << 2) | (2 if in_rel else 0) | (1 if in_beta else 0)
            if (ex := get_ref(tk)) is None:
                excel_ref_map[tk] = packed
            elif isinstance(ex, int):
                excel_ref_map[tk] = [ex, packed]
            else:
                ex.append(packed)

    col_scopes: dict[int, dict[str, _ScopeTriple]] = {1: {}, 2: {}, 3: {}}
    sub_scopes: dict[Locale, dict[int, _ScopeTriple]] = {"CHS": {}, "EN": {}}
    if has_dialogue:
        r_ch_m, b_ch_m = collection_chapter["REL"], collection_chapter["BETA"]
        r_act_m, b_act_m = collection_activities["REL"], collection_activities["BETA"]
        for cid in set(conversation_collection.values()):
            r_col, b_col = f"rel:{cid}", f"beta:{cid}"
            r_ch = (f"rel:{v}",) if (v := r_ch_m.get(cid)) is not None else ()
            b_ch = (f"beta:{v}",) if (v := b_ch_m.get(cid)) is not None else ()
            r_act = tuple(sorted(f"rel:{a}" for a in v)) if (v := r_act_m.get(cid)) else ()
            b_act = tuple(sorted(f"beta:{a}" for a in v)) if (v := b_act_m.get(cid)) else ()
            col_scopes[1][cid] = ((r_col,), r_ch, r_act)
            col_scopes[2][cid] = ((b_col,), b_ch, b_act)
            col_scopes[3][cid] = ((b_col, r_col), (*b_ch, *r_ch), (*b_act, *r_act))

        sub_acc: dict[Locale, dict[int, tuple[set[str], set[str], set[str]]]] = {
            "CHS": {},
            "EN": {},
        }
        for ch, cid, ch_id, doc_chs, doc_en in subtitle_rows:
            pfx = "beta" if ch == "BETA" else "rel"
            col_s, ch_s = f"{pfx}:{cid}", (f"{pfx}:{ch_id}" if ch_id is not None else None)
            act_s = (
                tuple(f"{pfx}:{a}" for a in v) if (v := collection_activities[ch].get(cid)) else ()
            )
            for loc_name, sid in (("CHS", doc_chs), ("EN", doc_en)):
                if sid is None:
                    continue
                if (triple := sub_acc[loc_name].get(sid)) is None:
                    triple = sub_acc[loc_name][sid] = (set(), set(), set())
                triple[0].add(col_s)
                if ch_s is not None:
                    triple[1].add(ch_s)
                if act_s:
                    triple[2].update(act_s)
        for loc in LOCALES:
            sub_scopes[loc] = {
                did: (tuple(sorted(c)), tuple(sorted(h)), tuple(sorted(a)))
                for did, (c, h, a) in sub_acc[loc].items()
            }

    return _SharedIndexMetadata(
        changelog_scopes={loc: {d: sorted(v) for d, v in cl_sets[loc].items()} for loc in LOCALES},
        excel_names=excel_names,
        excel_refs_by_key=excel_ref_map,
        has_dialogue=has_dialogue,
        conversation_collection=conversation_collection,
        collection_scopes=col_scopes,
        subtitle_scopes=sub_scopes,
    )


def _iter_cursor(
    cur: sqlite3.Cursor, batch_size: int = _FETCH_BATCH_SIZE
) -> Iterator[tuple[object, ...]]:
    while batch := cur.fetchmany(batch_size):
        yield from cast("list[tuple[object, ...]]", batch)


def _load_shared_metadata(conn: sqlite3.Connection) -> _SharedIndexMetadata:
    loc_chs = bm.LOCALE_CHS
    cl_cur = conn.execute(
        "SELECT DISTINCT locale, channel, change_kind, old_doc_id, new_doc_id "
        "FROM changelog_entries"
    )
    has_dialogue = (
        conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None
        or conn.execute("SELECT 1 FROM quest_subtitles LIMIT 1").fetchone() is not None
    )
    conv_col: dict[int, str] = {}
    col_ch: dict[Channel, dict[str, int]] = {"REL": {}, "BETA": {}}
    col_act: dict[Channel, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
    sub_rows: Iterable[_SubtitleSqlRow] = ()
    if has_dialogue:
        conv_col.update(conn.execute("SELECT conversation_id, collection_id FROM conversations"))
        for raw_ch, cid, ch_id in conn.execute(
            "SELECT channel, collection_id, chapter_id FROM quests WHERE chapter_id IS NOT NULL"
        ):
            col_ch["BETA" if raw_ch == "BETA" else "REL"][cid] = ch_id
        for ch in CHANNELS:
            col_act[ch], _ = load_primary_activity_maps(conn, ch)
        sub_rows = (
            (
                "BETA" if raw_ch == "BETA" else "REL",
                cast("str", cid),
                cast("int | None", ch_id),
                cast("int | None", d_c),
                cast("int | None", d_e),
            )
            for raw_ch, cid, ch_id, d_c, d_e in conn.execute(
                "SELECT qs.channel, q.collection_id, q.chapter_id, qs.doc_id_chs, qs.doc_id_en "
                "FROM quest_subtitles qs "
                "JOIN quests q ON q.channel = qs.channel AND q.quest_id = qs.quest_id"
            )
        )
    return _build_shared_metadata(
        changelog_rows=(
            (loc == loc_chs, ch == "BETA", cast("str", k), cast("int | None", o), cast("int", n))
            for loc, ch, k, o, n in _iter_cursor(cl_cur)
        ),
        excel_files=conn.execute("SELECT file_id, filename FROM excel_files"),
        excel_refs=cast(
            "Iterator[tuple[str, int, int, int]]",
            _iter_cursor(
                conn.execute("SELECT text_key, file_id, in_rel, in_beta FROM text_excel_refs")
            ),
        ),
        has_dialogue=has_dialogue,
        conversation_collection=conv_col,
        collection_chapter=col_ch,
        collection_activities=col_act,
        subtitle_rows=sub_rows,
    )


def write_dialogue_buckets(
    rows: Iterable[_DialogueRow], ranges: Sequence[tuple[int, int]], tmp_dir: Path, locale: Locale
) -> list[Path | None]:
    if not ranges:
        return []
    starts, ends = [lo for lo, _ in ranges], [hi for _, hi in ranges]
    buckets: list[list[_DialogueRow]] = [[] for _ in range(len(ranges))]
    for row in rows:
        idx = bisect_right(starts, row[0]) - 1
        if 0 <= idx < len(ranges) and row[0] < ends[idx]:
            buckets[idx].append(row)
    pfx = locale.lower()
    paths: list[Path | None] = []
    for idx, bucket in enumerate(buckets):
        if not bucket:
            paths.append(None)
            continue
        p = tmp_dir / f"dlg_{pfx}_{idx}.bin"
        p.write_bytes(encode_msgpack(bucket))
        bucket.clear()
        paths.append(p)
    return paths


def _split_dialogue_rows(
    raw_rows: Iterable[_DialogueSqlRow],
) -> dict[Locale, list[_DialogueRow]]:
    chs_rows: list[_DialogueRow] = []
    en_rows: list[_DialogueRow] = []
    for d_chs, d_en, cid, s1, s2, s3, role_raw, flags in raw_rows:
        if d_chs is None and d_en is None:
            continue
        role = s if role_raw is not None and (s := role_raw.strip()) else None
        if d_chs is not None:
            chs_rows.append((d_chs, cid, s1, s2, s3, role, flags))
        if d_en is not None:
            en_rows.append((d_en, cid, s1, s2, s3, role, flags))
    return {"CHS": chs_rows, "EN": en_rows}


def prepare_in_memory_stream_data_with_buckets(
    tmp_dir: Path,
    *,
    changelog_entries: Sequence[bm.ChangelogEntryRow],
    prepared_text: sw.PreparedTextWriteData,
    prepared_dialogue: sw.PreparedDialogueWriteData | None,
    shard_ranges_by_locale: Mapping[Locale, Sequence[tuple[int, int]]],
) -> tuple[Path, dict[Locale, list[Path | None]]]:
    has_dialogue = prepared_dialogue is not None and (
        bool(prepared_dialogue.unified_lines)
        or any(res.quest_subtitles for res in prepared_dialogue.by_channel.values())
    )
    dlg_buckets: dict[Locale, list[Path | None]] = {
        loc: [None] * len(shard_ranges_by_locale.get(loc, ())) for loc in LOCALES
    }
    conv_col: dict[int, str] = {}
    col_ch: dict[Channel, dict[str, int]] = {"REL": {}, "BETA": {}}
    col_act: dict[Channel, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
    sub_rows: list[tuple[Channel, str, int | None, int | None, int | None]] = []

    if has_dialogue:
        assert prepared_dialogue is not None
        conv_col = {cid: hdr[1] for cid, hdr, _ in prepared_dialogue.unified_convs}
        for ch in CHANNELS:
            if (res := prepared_dialogue.by_channel.get(ch)) is None:
                continue
            ch_quests: dict[int, list[int]] = defaultdict(list)
            acts: dict[str, set[int]] = defaultdict(set)
            q_info: dict[int, tuple[str, int | None]] = {}
            for q in res.quests:
                q_info[q.quest_id] = (q.collection_id, q.chapter_id)
                if q.chapter_id is not None:
                    col_ch[ch][q.collection_id] = q.chapter_id
                    ch_quests[q.chapter_id].append(q.quest_id)
                if q.activity_id is not None:
                    acts[f"quest:{q.quest_id}"].add(q.activity_id)
            for lk in res.activity_links:
                if lk.target_kind == "activity_talk":
                    acts[lk.target_id].add(lk.activity_id)
                elif lk.target_id.isascii() and lk.target_id.isdigit():
                    tid = int(lk.target_id)
                    if lk.target_kind == "quest":
                        acts[f"quest:{tid}"].add(lk.activity_id)
                    elif lk.target_kind == "chapter":
                        for qid in ch_quests.get(tid, ()):
                            acts[f"quest:{qid}"].add(lk.activity_id)
            col_act[ch] = dict(acts)
            for qs in res.quest_subtitles:
                if (qe := q_info.get(qs.quest_id)) is not None:
                    sub_rows.append((ch, qe[0], qe[1], qs.doc_id_chs, qs.doc_id_en))

        rows_by_loc = _split_dialogue_rows(
            (p[4], p[5], cid, p[6], p[7], p[8], p[10], in_rel | (in_beta << 1))
            for (_, cid, p, in_rel), in_beta in zip(
                prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
            )
        )
        for loc in LOCALES:
            dlg_buckets[loc] = write_dialogue_buckets(
                rows_by_loc[loc], shard_ranges_by_locale.get(loc, ()), tmp_dir, loc
            )
            rows_by_loc[loc].clear()

    meta = _build_shared_metadata(
        changelog_rows=(
            (e.locale == "CHS", e.channel == "BETA", e.change_kind, e.old_doc_id, e.new_doc_id)
            for e in changelog_entries
        ),
        excel_files=(
            (cast("int", r[0]), cast("str", r[1])) for r in prepared_text.excel_file_tuples
        ),
        excel_refs=((r[0], r[1], r[2], r[3]) for r in prepared_text.ref_tuples),
        has_dialogue=has_dialogue,
        conversation_collection=conv_col,
        collection_chapter=col_ch,
        collection_activities=col_act,
        subtitle_rows=sub_rows,
    )
    meta_path = tmp_dir / "shared_meta.bin"
    meta_path.write_bytes(encode_msgpack(meta))
    return meta_path, dlg_buckets


def prepare_parallel_stream_data(
    sqlite_path: Path, tmp_dir: Path
) -> tuple[Path, dict[Locale, list[_DialogueRow]] | None]:
    meta_path = tmp_dir / "shared_meta.bin"
    with closing(_open_conn(Path(sqlite_path).resolve())) as conn:
        meta = _load_shared_metadata(conn)
        meta_path.write_bytes(encode_msgpack(meta))
        if not meta.has_dialogue:
            return meta_path, None
        cur = conn.execute(
            "SELECT doc_id_chs, doc_id_en, conversation_id, speaker_id, "
            "override_speaker_id, title_speaker_id, talk_role_id, "
            "(in_rel | (in_beta << 1)) FROM dialogue_lines"
        )
        return meta_path, _split_dialogue_rows(
            cast("Iterator[_DialogueSqlRow]", _iter_cursor(cur, _FETCH_BATCH_SIZE * 2))
        )


def _finish_set[T: (int, str)](vals: set[T]) -> list[T]:
    return sorted(vals) if len(vals) > 1 else list(vals)


def _group_dialogue_rows(
    rows: Iterable[_DialogueRow],
) -> dict[int, _DialogueRow | list[_DialogueRow]]:
    by_doc: dict[int, _DialogueRow | list[_DialogueRow]] = {}
    get_doc = by_doc.get
    for row in rows:
        did = row[0]
        if (ex := get_doc(did)) is None:
            by_doc[did] = row
        elif isinstance(ex, list):
            ex.append(row)
        else:
            by_doc[did] = [ex, row]
    return by_doc


def _load_dialogue_bucket_map(
    bucket_path: Path, *, unlink: bool = True
) -> dict[int, _DialogueRow | list[_DialogueRow]]:
    try:
        rows = _DLG_BUCKET_DECODER.decode(bucket_path.read_bytes())
    finally:
        if unlink:
            bucket_path.unlink(missing_ok=True)
    return _group_dialogue_rows(rows)


def _add_excel_scopes(
    excel_scopes: set[str] | None,
    packed_refs: int | list[int],
    want_rel: bool,
    want_beta: bool,
    excel_names: Mapping[int, str],
) -> set[str]:
    out: set[str] = set() if excel_scopes is None else excel_scopes
    for packed in (packed_refs,) if isinstance(packed_refs, int) else packed_refs:
        name = excel_names[packed >> 2]
        if want_rel and (packed & 2):
            out.add(f"rel:{name}")
        if want_beta and (packed & 1):
            out.add(f"beta:{name}")
    return out


def _iter_doc_payloads_stream(
    locale: Locale,
    doc_rows: Iterable[_DocStreamRow],
    rec_iter: Iterator[_RecStreamRow],
    *,
    alpha_ranks: memoryview | Mapping[int, int] | None,
    alpha_base_id: int,
    meta: _SharedIndexMetadata,
    dialogue_by_doc: dict[int, _DialogueRow | list[_DialogueRow]] | None = None,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    rec_row: _RecStreamRow | None = next(rec_iter, None)
    cl_get = meta.changelog_scopes[locale].get
    ex_names, ex_refs_get = meta.excel_names, meta.excel_refs_by_key.get
    conv_coll_get = meta.conversation_collection.get
    col_rel_get, col_beta_get = meta.collection_scopes[1].get, meta.collection_scopes[2].get
    flag_col_gets = (None, col_rel_get, col_beta_get, meta.collection_scopes[3].get)
    ch_specs = ((1, "rel", col_rel_get), (2, "beta", col_beta_get))
    sub_get = meta.subtitle_scopes[locale].get
    dlg_get = dialogue_by_doc.get if dialogue_by_doc is not None else None
    alpha_view = alpha_ranks if isinstance(alpha_ranks, memoryview) else None
    alpha_vlen = len(alpha_view) if alpha_view is not None else 0
    alpha_map_get = alpha_ranks.get if isinstance(alpha_ranks, Mapping) else None

    rk_bit, ref_table, scopes_by_flags = _RK_BIT, _REF_TABLE, _SCOPES_BY_FLAGS
    flag_prefixes = _FLAG_PREFIXES
    src_names, src_ranks = _CODE_TO_SRC_NAME, _CODE_TO_SRC_RANK
    src_tm, src_sub, rk_ex = bm.TEXT_SOURCE_TEXTMAP, bm.TEXT_SOURCE_SUBTITLE, bm.REF_KIND_EXCEL
    u32_max, u24_mask = _U32_MAX, _U24_MASK

    for doc_id, text, ruby_json, v_code, doc_flags in doc_rows:
        if not text or (text[0].isspace() and not text.strip()):
            continue
        src_code = doc_flags & 3
        is_tm = src_code == src_tm

        while rec_row is not None and rec_row[0] < doc_id:
            rec_row = next(rec_iter, None)

        codes_all = codes_rel = codes_lrel = codes_lbeta = None
        rel_bits = beta_bits = 0
        ex_scopes: set[str] | None = None

        if rec_row is not None and rec_row[0] == doc_id:
            first_row, rec_row = rec_row, next(rec_iter, None)
            if rec_row is None or rec_row[0] != doc_id:
                _, pr, ex_k = first_row
                pc = pr >> 9
                codes_all = [pc]
                if pr & 4:
                    codes_rel = [pc]
                if pr & 1:
                    codes_lrel = [pc]
                if pr & 2:
                    codes_lbeta = [pc]
                if is_tm:
                    rk_r, rk_b = (pr >> 3) & 7, (pr >> 6) & 7
                    rel_bits, beta_bits = rk_bit[rk_r], rk_bit[rk_b]
                    if ex_k is not None and (p_refs := ex_refs_get(ex_k)) is not None:
                        ex_scopes = _add_excel_scopes(
                            None, p_refs, rk_r == rk_ex, rk_b == rk_ex, ex_names
                        )
            else:
                all_s: set[int] = set()
                rel_s: set[int] = set()
                lrel_s: set[int] = set()
                lbeta_s: set[int] = set()
                cur: _RecStreamRow | None = first_row
                while cur is not None:
                    _, pr, ex_k = cur
                    pc = pr >> 9
                    all_s.add(pc)
                    if pr & 4:
                        rel_s.add(pc)
                    if pr & 1:
                        lrel_s.add(pc)
                    if pr & 2:
                        lbeta_s.add(pc)
                    if is_tm:
                        rk_r, rk_b = (pr >> 3) & 7, (pr >> 6) & 7
                        rel_bits |= rk_bit[rk_r]
                        beta_bits |= rk_bit[rk_b]
                        if ex_k is not None and (p_refs := ex_refs_get(ex_k)) is not None:
                            ex_scopes = _add_excel_scopes(
                                ex_scopes, p_refs, rk_r == rk_ex, rk_b == rk_ex, ex_names
                            )
                    if rec_row is not None and rec_row[0] == doc_id:
                        cur, rec_row = rec_row, next(rec_iter, None)
                    else:
                        cur = None
                codes_all = _finish_set(all_s)
                codes_rel = _finish_set(rel_s) if rel_s else None
                codes_lrel = _finish_set(lrel_s) if lrel_s else None
                codes_lbeta = _finish_set(lbeta_s) if lbeta_s else None

        src_rank = src_ranks[src_code]
        ref_scopes_t, ref_rank = ref_table[(rel_bits << 3) | beta_bits] if is_tm else ((), 0)
        if alpha_view is not None:
            ridx = doc_id - alpha_base_id
            alpha_rank = int(alpha_view[ridx]) if 0 <= ridx < alpha_vlen else 0
        else:
            alpha_rank = alpha_map_get(doc_id, 0) if alpha_map_get is not None else 0

        m_fs, m_id = (v_code & u24_mask) << 36, doc_id & u32_max
        doc: dict[str, object] = {
            "doc_id": doc_id,
            "browse_newest_key": m_fs
            | ((3 - src_rank) << 34)
            | ((3 - ref_rank) << 32)
            | (u32_max - m_id),
            "browse_oldest_key": m_fs | (src_rank << 34) | (ref_rank << 32) | m_id,
            "alpha_rank": alpha_rank,
            "length_sort_key": (min(len(text), u32_max) << 32) | m_id,
            "text_source": src_names[src_code],
            "value_first_seen_code": v_code,
        }
        if st := scopes_by_flags[(doc_flags >> 2) & 7]:
            doc["scopes"] = list(st)
        if cls := cl_get(doc_id):
            doc["changelog_scopes"] = cls
        if codes_all is not None:
            doc["pair_first_seen_codes_all"] = codes_all
        if codes_rel is not None:
            doc["pair_first_seen_codes_rel"] = codes_rel
        if codes_lrel is not None:
            doc["pair_first_seen_codes_latest_rel"] = codes_lrel
        if codes_lbeta is not None:
            doc["pair_first_seen_codes_latest_beta"] = codes_lbeta
        if ref_scopes_t:
            doc["ref_scopes"] = list(ref_scopes_t)
        if ex_scopes:
            doc["excel_scopes"] = _finish_set(ex_scopes)

        if dlg_get is not None and (dlg_entry := dlg_get(doc_id)) is not None:
            if not isinstance(dlg_entry, list) and src_code != src_sub:
                _, cid, s1, s2, s3, role, d_flags = dlg_entry
                if d_flags in (1, 2, 3):
                    pfxs = flag_prefixes[d_flags]
                    if s2 is None and s3 is None:
                        if s1 is not None:
                            doc["speaker_scopes"] = [f"{p}:{s1}" for p in pfxs]
                    else:
                        doc["speaker_scopes"] = sorted(
                            {f"{p}:{s}" for s in (s1, s2, s3) if s is not None for p in pfxs}
                        )
                    if role is not None:
                        doc["talk_role_scopes"] = [f"{p}:{role}" for p in pfxs]
                    cget = flag_col_gets[d_flags]
                    assert cget is not None
                    if (col_id := conv_coll_get(cid)) is not None and (
                        cs := cget(col_id)
                    ) is not None:
                        doc["collection_scopes"] = list(cs[0])
                        if cs[1]:
                            doc["chapter_scopes"] = list(cs[1])
                        if cs[2]:
                            doc["activity_scopes"] = list(cs[2])
                yield text, ruby_json, doc
                continue
            spk_s: set[str] = set()
            role_s: set[str] = set()
            col_s: set[str] = set()
            ch_s: set[str] = set()
            act_s: set[str] = set()
            for _, cid, s1, s2, s3, role, d_flags in (
                dlg_entry if isinstance(dlg_entry, list) else (dlg_entry,)
            ):
                col_id = conv_coll_get(cid)
                for bit, pfx, cget in ch_specs:
                    if not (d_flags & bit):
                        continue
                    for spk in (s1, s2, s3):
                        if spk is not None:
                            spk_s.add(f"{pfx}:{spk}")
                    if role is not None:
                        role_s.add(f"{pfx}:{role}")
                    if col_id is not None and (cs := cget(col_id)) is not None:
                        col_s.update(cs[0])
                        ch_s.update(cs[1])
                        act_s.update(cs[2])
            if src_code == src_sub and (sub := sub_get(doc_id)) is not None:
                col_s.update(sub[0])
                ch_s.update(sub[1])
                act_s.update(sub[2])
            for fn, vals in (
                ("speaker_scopes", spk_s),
                ("talk_role_scopes", role_s),
                ("collection_scopes", col_s),
                ("chapter_scopes", ch_s),
                ("activity_scopes", act_s),
            ):
                if vals:
                    doc[fn] = _finish_set(vals)
        elif src_code == src_sub and (sub := sub_get(doc_id)) is not None:
            for fn, items in zip(
                ("collection_scopes", "chapter_scopes", "activity_scopes"), sub, strict=True
            ):
                if items:
                    doc[fn] = list(items)
        yield text, ruby_json, doc


def _load_or_cache_meta(
    key: str, loader: Callable[[], _SharedIndexMetadata]
) -> _SharedIndexMetadata:
    if (meta := _worker_meta_cache.get(key)) is None:
        meta = loader()
        _worker_meta_cache.clear()
        _worker_meta_cache[key] = meta
    return meta


def _map_alpha_ranks(
    stack: contextlib.ExitStack, alpha_file: Path | None, alpha_map: Mapping[int, int] | None
) -> memoryview | Mapping[int, int] | None:
    if alpha_file is not None and alpha_file.stat().st_size > 0:
        with alpha_file.open("rb") as fh:
            mapped = stack.enter_context(mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ))
        view = memoryview(mapped).cast("I")
        stack.callback(view.release)
        return view
    return alpha_map


def _iter_binary_recs(raw_u64: bytes, ex_list: list[tuple[int, str]]) -> Iterator[_RecStreamRow]:
    if not raw_u64:
        return
    mv = memoryview(raw_u64).cast("Q")
    try:
        ex_len, ex_pos = len(ex_list), 0
        next_ex = ex_list[0][0] if ex_len else -1
        for ridx in range(len(mv) >> 1):
            base = ridx << 1
            if ridx == next_ex:
                ek: str | None = ex_list[ex_pos][1]
                ex_pos += 1
                next_ex = ex_list[ex_pos][0] if ex_pos < ex_len else -1
            else:
                ek = None
            yield (mv[base], mv[base + 1], ek)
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
    alpha_file, alpha_base_id, alpha_map = alpha_source
    with contextlib.ExitStack() as stack:
        meta = _load_or_cache_meta(
            str(shared_meta_path), lambda: _META_DECODER.decode(shared_meta_path.read_bytes())
        )
        alpha_ranks = _map_alpha_ranks(stack, alpha_file, alpha_map)
        dlg = (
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
        yield from _iter_doc_payloads_stream(
            locale,
            doc_rows,
            _iter_binary_recs(raw_u64, ex_list),
            alpha_ranks=alpha_ranks,
            alpha_base_id=alpha_base_id,
            meta=meta,
            dialogue_by_doc=dlg,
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
    alpha_file, alpha_base_id, alpha_map = alpha_source
    with contextlib.ExitStack() as stack:
        conn = stack.enter_context(closing(_open_conn(resolved)))
        if doc_id_range is None:
            items_map, bounds_map = _scan_alpha_items(
                conn, "locale = ?", (bm.LOCALE_TO_CODE[locale],)
            )
            if (lb := bounds_map[locale]) is None:
                return
            alpha_ranks: memoryview | Mapping[int, int] | None = {
                did: rank for rank, (_, _, did) in enumerate(items_map[locale], start=1)
            }
            doc_id_range = (lb[0], lb[1] + 1)
            meta = _load_shared_metadata(conn)
        else:
            meta = (
                _load_or_cache_meta(
                    str(shared_meta_path),
                    lambda: _META_DECODER.decode(shared_meta_path.read_bytes()),
                )
                if shared_meta_path is not None
                else _load_or_cache_meta(str(resolved), lambda: _load_shared_metadata(conn))
            )
            alpha_ranks = _map_alpha_ranks(stack, alpha_file, alpha_map)

        dlg: dict[int, _DialogueRow | list[_DialogueRow]] | None = None
        if dialogue_preloaded:
            if dialogue_bucket_path is not None:
                dlg = _load_dialogue_bucket_map(dialogue_bucket_path)
        elif meta.has_dialogue:
            col = "doc_id_chs" if locale == "CHS" else "doc_id_en"
            dlg_cur = conn.execute(
                f"SELECT {col}, conversation_id, speaker_id, override_speaker_id, "
                f"title_speaker_id, talk_role_id, (in_rel | (in_beta << 1)) FROM dialogue_lines "
                f"WHERE {col} >= ? AND {col} < ? ORDER BY {col} ASC",
                doc_id_range,
            )
            dlg = _group_dialogue_rows(
                (did, cid, s1, s2, s3, s if rr is not None and (s := rr.strip()) else None, fl)
                for did, cid, s1, s2, s3, rr, fl in cast(
                    "Iterator[_DialogueRow]", _iter_cursor(dlg_cur)
                )
            )

        params = (*doc_id_range, bm.LOCALE_TO_CODE[locale])
        doc_cur = conn.execute(
            "SELECT doc_id, text, ruby_json, value_first_seen_code, "
            "text_source | (in_latest_rel << 2) | (in_latest_beta << 3) | (has_rel << 4) "
            "FROM distinct_texts WHERE doc_id >= ? AND doc_id < ? AND locale = ? "
            "ORDER BY doc_id ASC",
            params,
        )
        rec_cur = conn.execute(
            f"SELECT doc_id, (pair_first_seen_code << 9) | in_latest_rel | (in_latest_beta << 1) "
            f"| (has_rel << 2) | (ref_kind_rel << 3) | (ref_kind_beta << 6), "
            f"CASE WHEN ref_kind_rel = {bm.REF_KIND_EXCEL} OR ref_kind_beta = {bm.REF_KIND_EXCEL} "
            f"THEN text_key END FROM text_records "
            f"WHERE doc_id >= ? AND doc_id < ? AND locale = ? ORDER BY doc_id ASC",
            params,
        )
        yield from _iter_doc_payloads_stream(
            locale,
            cast("Iterator[_DocStreamRow]", _iter_cursor(doc_cur)),
            cast("Iterator[_RecStreamRow]", _iter_cursor(rec_cur)),
            alpha_ranks=alpha_ranks,
            alpha_base_id=alpha_base_id,
            meta=meta,
            dialogue_by_doc=dlg,
        )
