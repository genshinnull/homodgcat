from __future__ import annotations

import contextlib
import itertools
import mmap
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

_U32_MAX: Final = 0xFFFFFFFF

type _DialogueRow = tuple[int, int, int | None, int | None, int | None, str | None, int]
type _ScopeTriple = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
type _DocStreamRow = tuple[int, str, str, int, int, int]
type _RecStreamRow = tuple[int, int, str | None]
type _SubRow = tuple[str, str, int | None, int | None, int | None]
type _DlgMeta = tuple[
    dict[int, str],
    Mapping[str, Mapping[str, int]],
    Mapping[str, Mapping[str, set[int]]],
    Iterable[_SubRow],
]

_RK_BIT: Final = tuple(
    {bm.REF_KIND_DIALOGUE: 1, bm.REF_KIND_EXCEL: 2, bm.REF_KIND_NONE: 4}.get(c, 0) for c in range(8)
)
_SRC_NAMES: Final = tuple(bm.CODE_TO_TEXT_SOURCE[i] for i in range(3))
_SRC_RANKS: Final = tuple(TEXT_SOURCE_RANK[bm.CODE_TO_TEXT_SOURCE[i]] for i in range(3))
_SCOPES_BY_FLAGS: Final = tuple(
    tuple(n for b, n in ((1, "latest_rel"), (2, "latest_beta"), (4, "has_rel")) if m & b)
    for m in range(8)
)
_DLG_FIELDS: Final = (
    "speaker_scopes",
    "talk_role_scopes",
    "collection_scopes",
    "chapter_scopes",
    "activity_scopes",
)


def _build_ref_table() -> tuple[tuple[tuple[str, ...], int], ...]:
    defs = tuple(
        (_RK_BIT[k], bm.CODE_TO_REF_KIND[k], r)
        for r, k in enumerate((bm.REF_KIND_DIALOGUE, bm.REF_KIND_EXCEL, bm.REF_KIND_NONE))
    )
    out: list[tuple[tuple[str, ...], int]] = []
    for rb in range(8):
        rr = min((r for b, _, r in defs if rb & b), default=3)
        for bb in range(8):
            tags = [
                f"{p}:{lbl}" for b, lbl, _ in defs for p, m in (("rel", rb), ("beta", bb)) if m & b
            ]
            br = min((r for b, _, r in defs if bb & b), default=3)
            out.append((tuple(sorted(tags)), rr if rr < 3 else br))
    return tuple(out)


_REF_TABLE: Final = _build_ref_table()


class _SharedIndexMetadata(msgspec.Struct, kw_only=True, gc=False):
    changelog_scopes: dict[Locale, dict[int, list[str]]]
    excel_names: dict[int, str]
    excel_refs_by_key: dict[str, int | list[int]]
    conversation_collection: dict[int, str]
    collection_scopes: dict[Channel, dict[str, _ScopeTriple]]
    subtitle_scopes: dict[Locale, dict[int, _ScopeTriple]]


_META_DEC: Final = msgspec.msgpack.Decoder(_SharedIndexMetadata)
_DLG_DEC: Final = msgspec.msgpack.Decoder(list[_DialogueRow])
_DOCS_DEC: Final = msgspec.msgpack.Decoder(list[_DocStreamRow])
_RECS_DEC: Final = msgspec.msgpack.Decoder(tuple[bytes, list[tuple[int, str]]])
_EMPTY_LIST_BIN: Final = encode_msgpack([])
_DOC_TEXT_GETTER: Final = itemgetter(0, 1)
_worker_meta_cache: dict[str, _SharedIndexMetadata] = {}


def _build_alpha_items(
    pairs: Iterable[tuple[int, str]], locale: Locale
) -> list[tuple[str, str, int]]:
    items: list[tuple[str, str, int]] = []
    append = items.append
    if locale == "CHS":
        for did, text in pairs:
            if text and (not text[0].isspace() or text.strip()):
                append((chs_alpha_sort_key(text[:64], 32), text[:32], did))
    else:
        is_norm, norm = unicodedata.is_normalized, unicodedata.normalize
        for did, text in pairs:
            if text and (not text[0].isspace() or text.strip()):
                p = text[:96]
                key = p.lower() if p.isascii() or is_norm("NFKC", p) else norm("NFKC", p).lower()
                append((key, text[:80], did))
    items.sort()
    return items


def split_distinct_texts_by_locale(
    distinct_texts: Sequence[bm.DistinctTextRow],
) -> dict[Locale, list[bm.DistinctTextRow]]:
    by_loc: dict[Locale, list[bm.DistinctTextRow]] = {"CHS": [], "EN": []}
    prev, ordered = {"CHS": -1, "EN": -1}, {"CHS": True, "EN": True}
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


def write_locale_doc_shard(
    rows: Sequence[bm.DistinctTextRow],
    out_path: Path,
    *,
    span_id_by_mask: Mapping[int, int],
    span_meta_by_id: Mapping[int, tuple[int, int, int, int]],
) -> tuple[int, int]:
    src_get = bm.TEXT_SOURCE_TO_CODE.get
    sp_get, sm_get = span_id_by_mask.__getitem__, span_meta_by_id.__getitem__
    packed: list[_DocStreamRow] = []
    for r in rows:
        if (src := src_get(r.text_source)) is None:
            raise sw.check_locale_source_error("distinct_texts", r.locale, r.text_source)
        if r.text and (not r.text[0].isspace() or r.text.strip()):
            sid = sp_get(r.version_mask)
            fs_seq, has_rel, in_rel_m, in_beta_m = sm_get(sid)
            fl = (
                src
                | (((in_rel_m >> src) & 1) << 2)
                | (((in_beta_m >> src) & 1) << 3)
                | (has_rel << 4)
            )
            packed.append((r.doc_id, r.text, r.ruby_json, sid, fs_seq, fl))
    out_path.write_bytes(encode_msgpack(packed) if packed else _EMPTY_LIST_BIN)
    return rows[0].doc_id, rows[-1].doc_id + 1


def compute_alpha_key_from_mem_shard(shard_path: Path, locale: Locale) -> bytes:
    return encode_msgpack(
        _build_alpha_items(map(_DOC_TEXT_GETTER, _DOCS_DEC.decode(shard_path.read_bytes())), locale)
    )


def write_alpha_key_part_from_mem_shard(shard_path: Path, locale: Locale, out_path: Path) -> Path:
    out_path.write_bytes(compute_alpha_key_from_mem_shard(shard_path, locale))
    return out_path


def _build_shared_metadata(
    changelog_rows: Iterable[tuple[int, int, str, int | None, int]],
    excel_files: Iterable[tuple[int, str]],
    excel_refs: Iterable[tuple[str, int, int, int]],
    dlg_meta: _DlgMeta | None,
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

    conv_col: dict[int, str] = {}
    col_scopes: dict[Channel, dict[str, _ScopeTriple]] = {"REL": {}, "BETA": {}}
    sub_scopes: dict[Locale, dict[int, _ScopeTriple]] = {"CHS": {}, "EN": {}}
    if dlg_meta is not None:
        conv_col, col_ch, col_act, subtitle_rows = dlg_meta
        cids = set(conv_col.values())
        for ch, pfx in (("REL", "rel"), ("BETA", "beta")):
            ch_m, act_m = col_ch[ch], col_act[ch]
            col_scopes[ch] = {
                cid: (
                    (f"{pfx}:{cid}",),
                    (f"{pfx}:{v}",) if (v := ch_m.get(cid)) is not None else (),
                    tuple(sorted(f"{pfx}:{a}" for a in v)) if (v := act_m.get(cid)) else (),
                )
                for cid in cids
            }
        sub_acc: dict[Locale, dict[int, tuple[set[str], set[str], set[str]]]] = {
            "CHS": {},
            "EN": {},
        }
        for ch, cid, ch_id, doc_chs, doc_en in subtitle_rows:
            pfx = "beta" if ch == "BETA" else "rel"
            col_s, ch_s = f"{pfx}:{cid}", f"{pfx}:{ch_id}" if ch_id is not None else None
            act_s = tuple(f"{pfx}:{a}" for a in col_act[ch].get(cid, ()))
            for loc_name, sid in (("CHS", doc_chs), ("EN", doc_en)):
                if sid is not None:
                    c, h, a = sub_acc[loc_name].setdefault(sid, (set(), set(), set()))
                    c.add(col_s)
                    if ch_s is not None:
                        h.add(ch_s)
                    a.update(act_s)
        sub_scopes = {
            loc: {
                did: (tuple(sorted(c)), tuple(sorted(h)), tuple(sorted(a)))
                for did, (c, h, a) in sub_acc[loc].items()
            }
            for loc in LOCALES
        }

    return _SharedIndexMetadata(
        changelog_scopes={loc: {d: sorted(v) for d, v in cl_sets[loc].items()} for loc in LOCALES},
        excel_names=excel_names,
        excel_refs_by_key=excel_ref_map,
        conversation_collection=conv_col,
        collection_scopes=col_scopes,
        subtitle_scopes=sub_scopes,
    )


def prepare_in_memory_stream_data_with_buckets(
    tmp_dir: Path,
    *,
    changelog_entries: Sequence[bm.ChangelogEntryRow],
    prepared_text: sw.PreparedTextWriteData,
    prepared_dialogue: sw.PreparedDialogueWriteData | None,
    shard_ranges_by_locale: Mapping[Locale, Sequence[tuple[int, int]]],
) -> tuple[Path, dict[Locale, list[Path | None]]]:
    dlg_buckets: dict[Locale, list[Path | None]] = {
        loc: [None] * len(shard_ranges_by_locale.get(loc, ())) for loc in LOCALES
    }
    dlg_meta: _DlgMeta | None = None
    if prepared_dialogue is not None and (
        prepared_dialogue.unified_lines
        or any(res.quest_subtitles for res in prepared_dialogue.by_channel.values())
    ):
        conv_col = {cid: hdr[1] for cid, hdr, _ in prepared_dialogue.unified_convs}
        col_ch: dict[str, dict[str, int]] = {"REL": {}, "BETA": {}}
        col_act: dict[str, dict[str, set[int]]] = {"REL": {}, "BETA": {}}
        sub_rows: list[_SubRow] = []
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
                    tid, tk = int(lk.target_id), lk.target_kind
                    if tk == "quest":
                        acts[f"quest:{tid}"].add(lk.activity_id)
                    elif tk == "chapter":
                        for qid in ch_quests.get(tid, ()):
                            acts[f"quest:{qid}"].add(lk.activity_id)
            col_act[ch] = acts
            sub_rows.extend(
                (ch, qe[0], qe[1], qs.doc_id_chs, qs.doc_id_en)
                for qs in res.quest_subtitles
                if (qe := q_info.get(qs.quest_id)) is not None
            )
        dlg_meta = (conv_col, col_ch, col_act, sub_rows)

        plans = {
            loc: ([lo for lo, _ in rs], [hi for _, hi in rs], [[] for _ in rs])
            for loc in LOCALES
            for rs in (shard_ranges_by_locale.get(loc, ()),)
        }
        (cs, ce, cb), (es, ee, eb) = plans["CHS"], plans["EN"]
        nc, ne = len(cs), len(es)
        for (_, cid, p, ir), ib in zip(
            prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
        ):
            dc, de = p[4], p[5]
            if dc is None and de is None:
                continue
            rr = p[10]
            role, fl = (s if rr is not None and (s := rr.strip()) else None), ir | (ib << 1)
            if dc is not None and nc:
                idx = bisect_right(cs, dc) - 1
                if 0 <= idx < nc and dc < ce[idx]:
                    cb[idx].append((dc, cid, p[6], p[7], p[8], role, fl))
            if de is not None and ne:
                idx = bisect_right(es, de) - 1
                if 0 <= idx < ne and de < ee[idx]:
                    eb[idx].append((de, cid, p[6], p[7], p[8], role, fl))
        for loc in LOCALES:
            pfx = loc.lower()
            for idx, bkt in enumerate(plans[loc][2]):
                if bkt:
                    bp = tmp_dir / f"dlg_{pfx}_{idx}.bin"
                    bp.write_bytes(encode_msgpack(bkt))
                    bkt.clear()
                    dlg_buckets[loc][idx] = bp

    cl_iter = (
        (e.locale == "CHS", e.channel == "BETA", e.change_kind, e.old_doc_id, e.new_doc_id)
        for e in changelog_entries
    )
    ef_iter = ((cast("int", r[0]), cast("str", r[1])) for r in prepared_text.excel_file_tuples)
    er_iter = ((r[0], r[1], r[2], r[3]) for r in prepared_text.ref_tuples)
    meta = _build_shared_metadata(cl_iter, ef_iter, er_iter, dlg_meta)
    meta_path = tmp_dir / "shared_meta.bin"
    meta_path.write_bytes(encode_msgpack(meta))
    return meta_path, dlg_buckets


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


def _read_and_unlink[T](path: Path, decoder: msgspec.msgpack.Decoder[T], *, unlink: bool) -> T:
    try:
        return decoder.decode(path.read_bytes())
    finally:
        if unlink:
            path.unlink(missing_ok=True)


def _add_excel_scopes(
    excel_scopes: set[str] | None,
    ex_k: str,
    want_rel: bool,
    want_beta: bool,
    ex_refs_get: Callable[[str], int | list[int] | None],
    excel_names: Mapping[int, str],
) -> set[str] | None:
    if (packed_refs := ex_refs_get(ex_k)) is None:
        return excel_scopes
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
    alpha_ranks: memoryview | Mapping[int, int] | None,
    alpha_base_id: int,
    meta: _SharedIndexMetadata,
    dialogue_by_doc: dict[int, _DialogueRow | list[_DialogueRow]] | None = None,
) -> Iterator[tuple[str, str, dict[str, object]]]:
    rec_row: _RecStreamRow | None = next(rec_iter, None)
    cl_get, ex_names = meta.changelog_scopes[locale].get, meta.excel_names
    ex_refs_get, conv_coll_get = meta.excel_refs_by_key.get, meta.conversation_collection.get
    sub_get = meta.subtitle_scopes[locale].get
    cs_r, cs_b = meta.collection_scopes["REL"].get, meta.collection_scopes["BETA"].get
    ch_specs = ((1, "rel", cs_r), (2, "beta", cs_b))
    dlg_get = dialogue_by_doc.get if dialogue_by_doc is not None else None
    alpha_view = alpha_ranks if isinstance(alpha_ranks, memoryview) else None
    alpha_vlen = len(alpha_view) if alpha_view is not None else 0
    alpha_map_get = alpha_ranks.get if isinstance(alpha_ranks, Mapping) else None
    rk_bit, ref_table, scopes_by_flags = _RK_BIT, _REF_TABLE, _SCOPES_BY_FLAGS
    src_names, src_ranks, dlg_fields = _SRC_NAMES, _SRC_RANKS, _DLG_FIELDS
    src_tm, src_sub = bm.TEXT_SOURCE_TEXTMAP, bm.TEXT_SOURCE_SUBTITLE
    rk_ex, u32_max, add_ex = bm.REF_KIND_EXCEL, _U32_MAX, _add_excel_scopes
    rkr_shift, rkb_shift, rk_mask = (
        bm.REC_META_REF_KIND_REL_SHIFT,
        bm.REC_META_REF_KIND_BETA_SHIFT,
        bm.REC_META_REF_KIND_MASK,
    )

    for doc_id, text, ruby_json, doc_span_id, v_seq, doc_flags in doc_rows:
        if not text or (text[0].isspace() and not text.strip()):
            continue
        src_code = doc_flags & 3
        is_tm = src_code == src_tm
        while rec_row is not None and rec_row[0] < doc_id:
            rec_row = next(rec_iter, None)

        rec_span_ids: list[int] | None = None
        rel_bits = beta_bits = 0
        ex_scopes: set[str] | None = None
        if rec_row is not None and rec_row[0] == doc_id:
            first_row, rec_row = rec_row, next(rec_iter, None)
            if rec_row is None or rec_row[0] != doc_id:
                _, pr, ex_k = first_row
                rec_span_ids = [pr >> 32]
                if is_tm:
                    rk_r = (pr >> rkr_shift) & rk_mask
                    rk_b = (pr >> rkb_shift) & rk_mask
                    rel_bits, beta_bits = rk_bit[rk_r], rk_bit[rk_b]
                    if ex_k is not None:
                        ex_scopes = add_ex(
                            None, ex_k, rk_r == rk_ex, rk_b == rk_ex, ex_refs_get, ex_names
                        )
            else:
                span_set: set[int] = set()
                cur = first_row
                while True:
                    _, pr, ex_k = cur
                    span_set.add(pr >> 32)
                    if is_tm:
                        rk_r = (pr >> rkr_shift) & rk_mask
                        rk_b = (pr >> rkb_shift) & rk_mask
                        rel_bits |= rk_bit[rk_r]
                        beta_bits |= rk_bit[rk_b]
                        if ex_k is not None:
                            ex_scopes = add_ex(
                                ex_scopes, ex_k, rk_r == rk_ex, rk_b == rk_ex, ex_refs_get, ex_names
                            )
                    if rec_row is None or rec_row[0] != doc_id:
                        break
                    cur, rec_row = rec_row, next(rec_iter, None)
                rec_span_ids = _finish_set(span_set)

        src_rank = src_ranks[src_code]
        ref_scopes_t, ref_rank = ref_table[(rel_bits << 3) | beta_bits] if is_tm else ((), 0)
        if alpha_view is not None:
            alpha_rank = (
                int(alpha_view[i]) if 0 <= (i := doc_id - alpha_base_id) < alpha_vlen else 0
            )
        else:
            alpha_rank = alpha_map_get(doc_id, 0) if alpha_map_get is not None else 0
        m_fs, m_id = (max(0, v_seq) & 0xFFFFFF) << 36, doc_id & u32_max
        bn_key = m_fs | ((3 - src_rank) << 34) | ((3 - ref_rank) << 32) | (u32_max - m_id)
        doc: dict[str, object] = {
            "doc_id": doc_id,
            "browse_newest_key": bn_key,
            "browse_oldest_key": m_fs | (src_rank << 34) | (ref_rank << 32) | m_id,
            "alpha_rank": alpha_rank,
            "length_sort_key": (min(len(text), u32_max) << 32) | m_id,
            "text_source": src_names[src_code],
            "span_id": doc_span_id,
        }
        if st := scopes_by_flags[(doc_flags >> 2) & 7]:
            doc["scopes"] = list(st)
        if cls := cl_get(doc_id):
            doc["changelog_scopes"] = cls
        if rec_span_ids:
            doc["record_span_ids"] = rec_span_ids
        if ref_scopes_t:
            doc["ref_scopes"] = list(ref_scopes_t)
        if ex_scopes:
            doc["excel_scopes"] = _finish_set(ex_scopes)

        if dlg_get is not None and (dlg_entry := dlg_get(doc_id)) is not None:
            sets: tuple[set[str], ...] = (set(), set(), set(), set(), set())
            spk_s, role_s, col_s, ch_s, act_s = sets
            dlg_rows = dlg_entry if isinstance(dlg_entry, list) else (dlg_entry,)
            for _, cid, s1, s2, s3, role, d_flags in dlg_rows:
                col_id = conv_coll_get(cid)
                for bit, pfx, cget in ch_specs:
                    if not (d_flags & bit):
                        continue
                    spk_s.update(f"{pfx}:{spk}" for spk in (s1, s2, s3) if spk is not None)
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
            doc.update((fn, _finish_set(v)) for fn, v in zip(dlg_fields, sets, strict=True) if v)
        elif src_code == src_sub and (sub := sub_get(doc_id)) is not None:
            doc.update((fn, list(v)) for fn, v in zip(dlg_fields[2:], sub, strict=True) if v)
        yield text, ruby_json, doc


def _iter_binary_recs(raw_u64: bytes, ex_list: list[tuple[int, str]]) -> Iterator[_RecStreamRow]:
    if not raw_u64:
        return
    mv = memoryview(raw_u64).cast("Q")
    try:
        ex_len, ex_pos, next_ex = len(ex_list), 0, (ex_list[0][0] if ex_list else -1)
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
        key = str(shared_meta_path)
        if (meta := _worker_meta_cache.get(key)) is None:
            meta = _META_DEC.decode(shared_meta_path.read_bytes())
            _worker_meta_cache.clear()
            _worker_meta_cache[key] = meta
        alpha_ranks: memoryview | Mapping[int, int] | None = alpha_map
        if alpha_file is not None and alpha_file.stat().st_size > 0:
            with alpha_file.open("rb") as fh:
                mapped = stack.enter_context(mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ))
            view = memoryview(mapped).cast("I")
            stack.callback(view.release)
            alpha_ranks = view
        bp = dialogue_bucket_path
        dlg = (
            _group_dialogue_rows(_read_and_unlink(bp, _DLG_DEC, unlink=unlink_inputs))
            if bp
            else None
        )
        doc_rows = _read_and_unlink(docs_path, _DOCS_DEC, unlink=unlink_inputs)
        raw_u64, ex_list = _read_and_unlink(recs_path, _RECS_DEC, unlink=unlink_inputs)
        yield from _iter_doc_payloads_stream(
            locale,
            doc_rows,
            _iter_binary_recs(raw_u64, ex_list),
            alpha_ranks,
            alpha_base_id,
            meta,
            dlg,
        )


def iter_doc_payloads(
    sqlite_path: Path, locale: Locale
) -> Iterator[tuple[str, str, dict[str, object]]]:
    loc_code, loc_chs = bm.LOCALE_TO_CODE[locale], bm.LOCALE_CHS
    db_path = Path(sqlite_path).resolve()
    with closing(open_readonly_sqlite(db_path, cache_size=-65_536, mmap_size=536_870_912)) as conn:
        pairs = conn.execute(
            "SELECT doc_id, text FROM distinct_texts WHERE locale = ? ORDER BY doc_id", (loc_code,)
        ).fetchall()
        if not pairs:
            return
        alpha_ranks = {did: r for r, (_, _, did) in enumerate(_build_alpha_items(pairs, locale), 1)}
        dlg_meta: _DlgMeta | None = None
        dlg: dict[int, _DialogueRow | list[_DialogueRow]] | None = None
        if (
            conn.execute(
                "SELECT 1 FROM dialogue_lines UNION ALL SELECT 1 FROM quest_subtitles LIMIT 1"
            ).fetchone()
            is not None
        ):
            conv_col: dict[int, str] = dict(
                conn.execute("SELECT conversation_id, collection_id FROM conversations")
            )
            col_ch: dict[str, dict[str, int]] = {"REL": {}, "BETA": {}}
            for rch, cid, ch_id in conn.execute(
                "SELECT channel, collection_id, chapter_id FROM quests WHERE chapter_id IS NOT NULL"
            ):
                col_ch[rch][cid] = ch_id
            col_act: dict[str, dict[str, set[int]]] = {
                ch: load_primary_activity_maps(conn, ch)[0] for ch in CHANNELS
            }
            sub_sql = (
                "SELECT qs.channel, q.collection_id, q.chapter_id, qs.doc_id_chs, qs.doc_id_en "
                "FROM quest_subtitles qs JOIN quests q "
                "ON q.channel = qs.channel AND q.quest_id = qs.quest_id"
            )
            dlg_meta = (conv_col, col_ch, col_act, cast("Iterable[_SubRow]", conn.execute(sub_sql)))
            col = "doc_id_chs" if locale == "CHS" else "doc_id_en"
            dlg_sql = (
                f"SELECT {col}, conversation_id, speaker_id, override_speaker_id, "
                f"title_speaker_id, talk_role_id, (in_rel | (in_beta << 1)) FROM dialogue_lines "
                f"WHERE {col} IS NOT NULL ORDER BY {col} ASC"
            )
            dlg = _group_dialogue_rows(
                (did, cid, s1, s2, s3, s if rr is not None and (s := rr.strip()) else None, fl)
                for did, cid, s1, s2, s3, rr, fl in conn.execute(dlg_sql)
            )
        cl_sql = (
            "SELECT DISTINCT locale = ?, channel = 'BETA', change_kind, old_doc_id, new_doc_id "
            "FROM changelog_entries"
        )
        meta = _build_shared_metadata(
            conn.execute(cl_sql, (loc_chs,)),
            conn.execute("SELECT file_id, filename FROM excel_files"),
            conn.execute("SELECT text_key, file_id, in_rel, in_beta FROM text_excel_refs"),
            dlg_meta,
        )
        span_meta: dict[int, tuple[int, int, int, int]] = {
            int(sid): (int(fs), int(hr), int(irm), int(ibm))
            for sid, fs, hr, irm, ibm in conn.execute(
                "SELECT span_id, first_seen_seq, has_rel, in_latest_rel_mask, in_latest_beta_mask "
                "FROM version_spans"
            )
        }
        doc_sql = (
            "SELECT doc_id, text, ruby_json, span_id, text_source "
            "FROM distinct_texts WHERE locale = ? ORDER BY doc_id ASC"
        )

        def _iter_docs() -> Iterator[_DocStreamRow]:
            sm_get = span_meta.__getitem__
            rows = cast(
                "Iterator[tuple[int, str, str, int, int]]",
                conn.execute(doc_sql, (loc_code,)),
            )
            for did, text, rj, sid, src in rows:
                fs, hr, irm, ibm = sm_get(sid)
                fl = src | (((irm >> src) & 1) << 2) | (((ibm >> src) & 1) << 3) | (hr << 4)
                yield (did, text, rj, sid, fs, fl)

        rkr_s, rkb_s, rk_m = (
            bm.REC_META_REF_KIND_REL_SHIFT,
            bm.REC_META_REF_KIND_BETA_SHIFT,
            bm.REC_META_REF_KIND_MASK,
        )
        rec_sql = (
            f"SELECT doc_id, (span_id << 32) | meta, "
            f"CASE WHEN ((meta >> {rkr_s}) & {rk_m}) = {bm.REF_KIND_EXCEL} "
            f"OR ((meta >> {rkb_s}) & {rk_m}) = {bm.REF_KIND_EXCEL} "
            f"THEN text_key END FROM text_records WHERE locale = ? ORDER BY doc_id ASC"
        )
        yield from _iter_doc_payloads_stream(
            locale,
            _iter_docs(),
            conn.execute(rec_sql, (loc_code,)),
            alpha_ranks,
            0,
            meta,
            dlg,
        )
