from __future__ import annotations

import contextlib
import itertools
import sqlite3
from array import array
from collections import Counter, defaultdict
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter
from pathlib import Path
from typing import Final, cast

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.core.codec import encode_msgpack, staging_path
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.resources import detect_memory_bytes, resolve_build_concurrency
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.types import CHANNELS, Channel, Locale
from homodgcat.dialogue import models as dm
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL

type _OptInt = int | None
type _OptStr = str | None
type _SqlValue = int | str | bytes | None
type _SqlRow = tuple[_SqlValue, ...]
type _DialogueLookup = tuple[
    dict[str, int], set[tuple[str, int]], dict[str, int], set[tuple[str, int]]
]
type _DialogueInput = Mapping[Channel, dm.DialogueBuildResult] | dm.DialogueBuildResult | None
type _ConvHeader = tuple[
    str, str, _OptInt, str, _OptInt, _OptStr, int, int, _OptStr, str, str, int, str
]
type _LinePayload = tuple[
    str, int, int, str, _OptInt, _OptInt, _OptInt, _OptInt, _OptInt, _OptStr, _OptStr, int, str
]
type _ExcelRefTuple = tuple[str, int, int, int, int, int, int, int]
type _SpanMeta = tuple[int, int, int, int]
type _SpkMetric = dm.CollectionSpeakerCountRecord | dm.DialogueChangelogSpeakerRecord

_JSON_ENCODER: Final = msgspec.json.Encoder()
_EMPTY_LOOKUP: Final[_DialogueLookup] = ({}, set(), {}, set())
_EMPTY_REC_SHARD: Final = encode_msgpack((b"", []))
_EXHAUSTED_DOC_ID: Final = 1 << 63
_STAGING_PRAGMAS: Final = (
    "page_size = 8192",
    "synchronous = OFF",
    "journal_mode = OFF",
    "temp_store = MEMORY",
    "cache_size = -1048576",
    "locking_mode = EXCLUSIVE",
    "foreign_keys = OFF",
)
_PLAIN_DLG_TABLES: Final[tuple[tuple[str, str, tuple[str, ...], bool], ...]] = (
    ("activity_links", "", ("activity_id", "target_kind", "target_id"), False),
    ("quests", "", ("quest_id",), False),
    ("subquests", "", ("subquest_id",), True),
    ("quest_subtitles", "", ("quest_id", "cutscene_id", "subtitle_key"), False),
    ("dialogue_changelog_collections", "changelog_collections", ("collection_id",), False),
    ("redacted_collection_voice_cues", "redacted_voice_cues", ("collection_id", "seq_idx"), False),
)


@dataclass(slots=True)
class PreparedVersionSpans:
    span_rows: list[_SqlRow]
    span_id_by_mask: dict[int, int]
    span_meta_by_id: dict[int, _SpanMeta]


@dataclass(slots=True)
class PreparedTextWriteData:
    excel_file_tuples: list[_SqlRow]
    ref_tuples: list[_ExcelRefTuple]
    content_tuples: list[_SqlRow]
    diff_tuples: list[_SqlRow]
    ordered_records: list[bm.TextRecordRow]
    version_spans: PreparedVersionSpans
    record_metas: array[int]


@dataclass(slots=True)
class PreparedDialogueWriteData:
    by_channel: dict[Channel, dm.DialogueBuildResult]
    speaker_rows: list[_SqlRow]
    speaker_maps: dict[Channel, dict[int, int]]
    unified_convs: list[tuple[int, _ConvHeader, int]]
    conv_in_beta: bytearray
    unified_lines: list[tuple[int, int, _LinePayload, int]]
    line_in_beta: bytearray
    remapped_changelog_lines: dict[Channel, list[dm.DialogueChangelogLineRecord]]
    role_type_ids: dict[str, int]


class _RecShardBuf:
    __slots__ = ("ex", "ex_append", "hi", "idx", "lo", "targets", "u64", "u64_append")

    def __init__(self, targets: Sequence[tuple[int, int, Path]]) -> None:
        self.targets, self.idx = targets, 0
        self.lo, self.hi = targets[0][:2] if targets else (_EXHAUSTED_DOC_ID, _EXHAUSTED_DOC_ID)
        self.u64: array[int] = array("Q")
        self.ex: list[tuple[int, str]] = []
        self.u64_append, self.ex_append = self.u64.append, self.ex.append

    def advance(self, doc_id: int) -> bool:
        n = len(self.targets)
        while self.idx < n and doc_id >= self.hi:
            p = self.targets[self.idx][2]
            if self.u64:
                p.write_bytes(encode_msgpack((self.u64.tobytes(), self.ex)))
                del self.u64[:]
                self.ex.clear()
            else:
                p.write_bytes(_EMPTY_REC_SHARD)
            self.idx += 1
            self.lo, self.hi = (
                self.targets[self.idx][:2] if self.idx < n else (_EXHAUSTED_DOC_ID,) * 2
            )
        return doc_id >= self.lo


def normalize_dialogue_input(dialogue: _DialogueInput) -> dict[Channel, dm.DialogueBuildResult]:
    if dialogue is None:
        return {}
    if isinstance(dialogue, dm.DialogueBuildResult):
        return {"REL": dialogue}
    return {ch: dialogue[ch] for ch in CHANNELS if ch in dialogue}


def check_locale_source_error(table: str, locale: str, source: str) -> sqlite3.IntegrityError:
    return sqlite3.IntegrityError(
        f"CHECK constraint failed for {table}: locale={locale!r}, source={source!r}"
    )


def _norm_pair(chs: str, en: str) -> tuple[str, str, str, str]:
    return chs, en, normalize_for_search(chs) if chs else "", normalize_for_search(en) if en else ""


def _compact_next_json(s: str, nid: int) -> str:
    return "+" if len(s) > 2 and "," not in s and s == f"[{nid + 1}]" else s


def _remap_variants(variants: Sequence[bm.SpeakerVariantCount], smap: Mapping[int, int]) -> str:
    if not variants:
        return ""
    rem = [
        bm.SpeakerVariantCount(speaker_id=smap[x.speaker_id], line_count=x.line_count)
        for x in variants
    ]
    rem.sort(key=lambda x: (-x.line_count, x.speaker_id))
    return bm.encode_speaker_variants(rem)


def _astuple(item: msgspec.Struct) -> _SqlRow:
    return cast("_SqlRow", msgspec.structs.astuple(item))


def _set_pragmas(conn: sqlite3.Connection, *pragmas: str) -> None:
    for pragma in pragmas:
        conn.execute(f"PRAGMA {pragma}")


@contextlib.contextmanager
def sqlite_transaction(conn: sqlite3.Connection) -> Generator[None]:
    conn.execute("BEGIN")
    try:
        yield
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _insert_rows(
    conn: sqlite3.Connection, table: str, rows: Iterable[_SqlRow], *, bulk: bool = False
) -> None:
    row_iter = iter(rows)
    if (first := next(row_iter, None)) is None:
        return
    cols, all_rows = len(first), itertools.chain((first,), row_iter)
    ph, prefix = f"({','.join('?' * cols)})", f"INSERT INTO {table} VALUES "
    if not bulk:
        conn.executemany(prefix + ph, all_rows)
        return
    batch_rows = max(1, min(2_000, 30_000 // cols))
    full_len, rem = batch_rows * cols, []

    def _chunks() -> Iterator[list[_SqlValue]]:
        for batch in itertools.batched(all_rows, batch_rows, strict=False):
            flat = list(itertools.chain.from_iterable(batch))
            if len(flat) == full_len:
                yield flat
            else:
                rem.extend(flat)

    conn.executemany(prefix + ",".join([ph] * batch_rows), _chunks())
    if rem:
        conn.execute(prefix + ",".join([ph] * (len(rem) // cols)), rem)


def open_sqlite_staging(target_path: Path) -> tuple[sqlite3.Connection, Path]:
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = staging_path(target)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        _set_pragmas(conn, *_STAGING_PRAGMAS)
        for ddl in TABLES_DDL:
            conn.execute(ddl)
        return conn, tmp_path
    except BaseException:
        if conn is not None:
            conn.close()
        tmp_path.unlink(missing_ok=True)
        raise


def _prepare_excel_data(
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow],
    excel_diffs: Iterable[bm.ExcelDiffRow],
    dlg_keys: Mapping[Channel, set[str]],
    span_id_by_mask: Mapping[int, int],
) -> tuple[list[_SqlRow], list[_ExcelRefTuple], list[_SqlRow], list[_SqlRow], set[str], set[str]]:
    file_list, raw_refs = list(excel_files), list(excel_refs)
    fid_map = {ef.filename: ef.file_id for ef in file_list}
    rel_dlg, beta_dlg = dlg_keys.get("REL", set()), dlg_keys.get("BETA", set())
    pruned_rel = bool(rel_dlg) and any(r.in_rel and r.text_key in rel_dlg for r in raw_refs)
    pruned_beta = bool(beta_dlg) and any(r.in_beta and r.text_key in beta_dlg for r in raw_refs)
    pruned_any = pruned_rel or pruned_beta

    rel_cnts: dict[int, int] = {}
    beta_cnts: dict[int, int] = {}
    ex_rel: set[str] = set()
    ex_beta: set[str] = set()
    fid_get, rel_has, beta_has = fid_map.__getitem__, rel_dlg.__contains__, beta_dlg.__contains__
    rc_get, bc_get, er_add, eb_add = rel_cnts.get, beta_cnts.get, ex_rel.add, ex_beta.add
    ref_tuples: list[_ExcelRefTuple] = []
    append_ref = ref_tuples.append
    for r in raw_refs:
        tk, fid = r.text_key, fid_get(r.filename)
        in_r = r.in_rel and (not pruned_rel or not rel_has(tk))
        in_b = r.in_beta and (not pruned_beta or not beta_has(tk))
        if pruned_any and not (in_r or in_b):
            continue
        if in_r:
            rel_cnts[fid] = rc_get(fid, 0) + 1
            er_add(tk)
        if in_b:
            beta_cnts[fid] = bc_get(fid, 0) + 1
            eb_add(tk)
        r_m = (r.first_line_rel, r.match_count_rel) if (in_r or not pruned_rel) else (0, 0)
        b_m = (r.first_line_beta, r.match_count_beta) if (in_b or not pruned_beta) else (0, 0)
        append_ref((tk, fid, 1 if in_r else 0, 1 if in_b else 0, *r_m, *b_m))
    ref_tuples.sort()

    rel_ids, beta_ids = set(rel_cnts), set(beta_cnts)
    pruned_names: dict[Channel, set[str]] = {
        ch: {f.filename for f in file_list if pr and getattr(f, attr) and f.file_id not in ids}
        for ch, pr, attr, ids in (
            ("REL", pruned_rel, "in_rel", rel_ids),
            ("BETA", pruned_beta, "in_beta", beta_ids),
        )
    }
    file_tuples: list[_SqlRow] = []
    for ef in file_list:
        fid = ef.file_id
        in_r, in_b = (fid in rel_ids, fid in beta_ids) if pruned_any else (ef.in_rel, ef.in_beta)
        if pruned_any and not (in_r or in_b):
            continue
        zr, zb = int(in_r or not pruned_any), int(in_b or not pruned_any)
        hr = rel_cnts.get(fid, 0) if pruned_any else ef.hash_count_rel
        hb = beta_cnts.get(fid, 0) if pruned_any else ef.hash_count_beta
        sid = span_id_by_mask[ef.version_mask]
        head = (fid, ef.filename, ef.filename.casefold(), sid, int(in_r), int(in_b))
        l_pair = (ef.line_count_rel * zr, ef.line_count_beta * zb, hr, hb)
        r_pair = (ef.record_count_rel * zr, ef.record_count_beta * zb)
        b_pair = (ef.byte_size_rel * zr, ef.byte_size_beta * zb)
        file_tuples.append((*head, *l_pair, *r_pair, *b_pair))
    content_tuples: list[_SqlRow] = [
        (fid, str(c.channel), c.content_zstd, c.line_hashes_zstd)
        for c in excel_file_contents
        if (fid := fid_map.get(c.filename)) is not None
        and (not pruned_any or fid in (rel_ids if c.channel == "REL" else beta_ids))
    ]
    loc_c = bm.LOCALE_TO_CODE
    diff_tuples: list[_SqlRow] = [
        (d.channel, loc_c[d.locale], *_astuple(d)[2:])
        for d in excel_diffs
        if d.filename not in pruned_names[d.channel]
    ]
    return file_tuples, ref_tuples, content_tuples, diff_tuples, ex_rel, ex_beta


def _build_dialogue_lookups(
    lines: Iterable[tuple[int, int, str, _OptInt, _OptInt]],
) -> tuple[dict[Channel, set[str]], dict[Channel, _DialogueLookup]]:
    keys: dict[Channel, set[str]] = {"REL": set(), "BETA": set()}
    lks: dict[Channel, _DialogueLookup] = {ch: ({}, set(), {}, set()) for ch in CHANNELS}
    rk_add, bk_add = keys["REL"].add, keys["BETA"].add
    (rc_p, rc_e, re_p, re_e), (bc_p, bc_e, be_p, be_e) = lks["REL"], lks["BETA"]
    rc_sd, rc_ea, re_sd, re_ea = rc_p.setdefault, rc_e.add, re_p.setdefault, re_e.add
    bc_sd, bc_ea, be_sd, be_ea = bc_p.setdefault, bc_e.add, be_p.setdefault, be_e.add
    for in_r, in_b, tk, dc, de in lines:
        if in_r:
            rk_add(tk)
            if dc is not None and rc_sd(tk, dc) != dc:
                rc_ea((tk, dc))
            if de is not None and re_sd(tk, de) != de:
                re_ea((tk, de))
        if in_b:
            bk_add(tk)
            if dc is not None and bc_sd(tk, dc) != dc:
                bc_ea((tk, dc))
            if de is not None and be_sd(tk, de) != de:
                be_ea((tk, de))
    return keys, lks


def prepare_version_spans(
    versions: Iterable[bm.VersionRow],
    distinct_texts: Iterable[bm.DistinctTextRow],
    text_records: Iterable[bm.TextRecordRow],
    excel_files: Iterable[bm.ExcelFileRow] = (),
) -> PreparedVersionSpans:
    ver_list = list(versions)
    n_vers = len(ver_list)
    rel_mask = sum(1 << v.seq_idx for v in ver_list if v.channel == "REL")
    has_beta = any(v.channel == "BETA" for v in ver_list)
    rel_bits: list[int] = []
    beta_bits: list[int] = []
    for attr in ("has_textmap", "has_readable", "has_subtitle"):
        r_seq = next(
            (v.seq_idx for v in reversed(ver_list) if v.channel == "REL" and getattr(v, attr)),
            None,
        )
        b_seq = (
            next(
                (v.seq_idx for v in reversed(ver_list) if v.channel == "BETA" and getattr(v, attr)),
                r_seq,
            )
            if has_beta
            else None
        )
        rel_bits.append((1 << r_seq) if r_seq is not None else 0)
        beta_bits.append((1 << b_seq) if b_seq is not None else 0)

    mask_get = attrgetter("version_mask")
    counts: Counter[int] = Counter(map(mask_get, distinct_texts))
    counts.update(map(mask_get, text_records))
    counts.update(map(mask_get, excel_files))

    ord_masks = sorted(counts.items(), key=lambda x: (-x[1], x[0]))
    span_id_by_mask: dict[int, int] = {}
    span_rows: list[_SqlRow] = []
    span_meta_by_id: dict[int, _SpanMeta] = {}
    rb0, rb1, rb2 = rel_bits
    bb0, bb1, bb2 = beta_bits
    for sid, (mask, _) in enumerate(ord_masks, start=1):
        span_id_by_mask[mask] = sid
        fs = bm.mask_first_seen_seq(mask)
        ls = bm.mask_last_seen_seq(mask)
        rm = mask & rel_mask
        hr = 1 if rm else 0
        lsr = bm.mask_last_seen_seq(rm) if rm else -1
        irm = (1 if mask & rb0 else 0) | (2 if mask & rb1 else 0) | (4 if mask & rb2 else 0)
        ibm = (1 if mask & bb0 else 0) | (2 if mask & bb1 else 0) | (4 if mask & bb2 else 0)
        blob = bm.encode_version_mask(mask, n_vers)
        span_rows.append((sid, fs, ls, lsr, hr, irm, ibm, blob))
        span_meta_by_id[sid] = (fs, hr, irm, ibm)
    return PreparedVersionSpans(span_rows, span_id_by_mask, span_meta_by_id)


def _prepare_records_and_ref_kinds(
    records: Iterable[bm.TextRecordRow],
    populate: bool,
    dialogue_lookups: Mapping[Channel, _DialogueLookup],
    excel_keys: tuple[set[str], set[str]],
    span_id_by_mask: Mapping[int, int],
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
) -> tuple[list[bm.TextRecordRow], array[int]]:
    ordered = sorted(records, key=attrgetter("doc_id"))
    loc_get, src_get = bm.LOCALE_TO_CODE.get, bm.TEXT_SOURCE_TO_CODE.get
    sp_get = span_id_by_mask.__getitem__
    src_tm, rk_o, rk_n = bm.TEXT_SOURCE_TEXTMAP, bm.REF_KIND_OTHER, bm.REF_KIND_NONE
    rk_e, rk_d = bm.REF_KIND_EXCEL, bm.REF_KIND_DIALOGUE
    rkr_shift, rkb_shift, fs_shift = (
        bm.REC_META_REF_KIND_REL_SHIFT,
        bm.REC_META_REF_KIND_BETA_SHIFT,
        bm.REC_META_FIRST_SEEN_SEQ_SHIFT,
    )
    record_metas: array[int] = array("I", [0]) * len(ordered)
    bufs = (
        tuple(_RecShardBuf(rec_shard_targets.get(loc, ())) for loc in ("CHS", "EN"))
        if rec_shard_targets is not None
        else ()
    )
    rc_p, rc_e, re_p, re_e = dialogue_lookups.get("REL", _EMPTY_LOOKUP)
    bc_p, bc_e, be_p, be_e = dialogue_lookups.get("BETA", _EMPTY_LOOKUP)
    rel_p, rel_e, rel_he = (rc_p.get, re_p.get), (rc_e, re_e), (bool(rc_e), bool(re_e))
    beta_p, beta_e, beta_he = (bc_p.get, be_p.get), (bc_e, be_e), (bool(bc_e), bool(be_e))
    in_rel_ex, in_beta_ex = excel_keys[0].__contains__, excel_keys[1].__contains__

    for idx, rec in enumerate(ordered):
        if (lc := loc_get(rec.locale)) is None or (sc := src_get(rec.text_source)) is None:
            raise check_locale_source_error("text_records", rec.locale, rec.text_source)
        did, in_r, in_b = rec.doc_id, rec.in_latest_rel, rec.in_latest_beta
        ex_key: _OptStr = None
        rkr = rkb = rk_o
        if populate and sc == src_tm and (in_r or in_b):
            tk = rec.text_key
            if in_r:
                if rel_p[lc](tk) == did or (rel_he[lc] and (tk, did) in rel_e[lc]):
                    rkr = rk_d
                elif in_rel_ex(tk):
                    rkr, ex_key = rk_e, tk
                else:
                    rkr = rk_n
            if in_b:
                if beta_p[lc](tk) == did or (beta_he[lc] and (tk, did) in beta_e[lc]):
                    rkb = rk_d
                elif in_beta_ex(tk):
                    rkb, ex_key = rk_e, tk
                else:
                    rkb = rk_n
        meta = (
            (rec.pair_first_seen_seq << fs_shift)
            | (1 if in_r else 0)
            | (2 if in_b else 0)
            | (4 if rec.has_rel else 0)
            | (rkr << rkr_shift)
            | (rkb << rkb_shift)
        )
        record_metas[idx] = meta
        if bufs:
            buf = bufs[lc]
            if did >= buf.lo and (did < buf.hi or buf.advance(did)):
                if ex_key is not None:
                    buf.ex_append((len(buf.u64) >> 1, ex_key))
                u64_app = buf.u64_append
                u64_app(did)
                u64_app((sp_get(rec.version_mask) << 32) | meta)
    for buf in bufs:
        buf.advance(_EXHAUSTED_DOC_ID)
    return ordered, record_metas


def prepare_text_write_data(
    *,
    versions: Iterable[bm.VersionRow] = (),
    distinct_texts: Iterable[bm.DistinctTextRow] = (),
    text_records: Iterable[bm.TextRecordRow],
    excel_files: Iterable[bm.ExcelFileRow],
    excel_refs: Iterable[bm.ExcelRefRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared_dialogue: PreparedDialogueWriteData | None = None,
    rec_shard_targets: Mapping[Locale, Sequence[tuple[int, int, Path]]] | None = None,
    pre_version_spans: PreparedVersionSpans | None = None,
) -> PreparedTextWriteData:
    if prepared_dialogue is not None:
        populate = True if populate_ref_kinds is None else populate_ref_kinds
        line_iter: Iterable[tuple[int, int, str, _OptInt, _OptInt]] = (
            (ir, ib, p[3], p[4], p[5])
            for (_, _, p, ir), ib in zip(
                prepared_dialogue.unified_lines, prepared_dialogue.line_in_beta, strict=True
            )
        )
    else:
        by_ch = normalize_dialogue_input(dialogue_result)
        populate = bool(by_ch) if populate_ref_kinds is None else populate_ref_kinds
        line_iter = (
            (int(ch == "REL"), int(ch == "BETA"), ln.text_key, ln.doc_id_chs, ln.doc_id_en)
            for ch in CHANNELS
            if (res := by_ch.get(ch)) is not None
            for ln in res.dialogue_lines
        )
    rec_seq = text_records if isinstance(text_records, Sequence) else list(text_records)
    ef_seq = excel_files if isinstance(excel_files, Sequence) else list(excel_files)
    ver_spans = (
        pre_version_spans
        if pre_version_spans is not None
        else prepare_version_spans(versions, distinct_texts, rec_seq, ef_seq)
    )
    dlg_keys, dlg_lookups = _build_dialogue_lookups(line_iter)
    ef_t, ref_t, cnt_t, diff_t, ex_r, ex_b = _prepare_excel_data(
        ef_seq, excel_refs, excel_file_contents, excel_diffs, dlg_keys, ver_spans.span_id_by_mask
    )
    dlg_keys.clear()
    ord_recs, rec_metas = _prepare_records_and_ref_kinds(
        rec_seq,
        populate,
        dlg_lookups,
        (ex_r, ex_b),
        ver_spans.span_id_by_mask,
        rec_shard_targets=rec_shard_targets,
    )
    return PreparedTextWriteData(ef_t, ref_t, cnt_t, diff_t, ord_recs, ver_spans, rec_metas)


def _iter_distinct_text_rows(
    distinct_texts: Iterable[bm.DistinctTextRow],
    span_id_by_mask: Mapping[int, int],
) -> Iterator[_SqlRow]:
    loc_get, src_get, sp_get = (
        bm.LOCALE_TO_CODE.get,
        bm.TEXT_SOURCE_TO_CODE.get,
        span_id_by_mask.__getitem__,
    )
    for r in distinct_texts:
        if (lc := loc_get(r.locale)) is None or (sc := src_get(r.text_source)) is None:
            raise check_locale_source_error("distinct_texts", r.locale, r.text_source)
        yield (r.doc_id, lc, sc, r.text, r.ruby_json, sp_get(r.version_mask))


def _backfill_changelog_diffs(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """SELECT c.channel, c.locale, c.text_source, c.text_key, c.old_doc_id, c.new_doc_id,
        od.text, nd.text FROM changelog_entries c
        JOIN distinct_texts od ON od.doc_id = c.old_doc_id
        JOIN distinct_texts nd ON nd.doc_id = c.new_doc_id
        WHERE c.change_kind = 'modified' AND c.diff_json = ''"""
    ).fetchall()
    cache: dict[tuple[int, int, int], str] = {}
    updates: list[tuple[str, str, int, int, str]] = []
    for ch, loc, src, tk, oid, nid, ot, nt in rows:
        if (enc := cache.get(ck := (loc, oid, nid))) is None:
            enc = cache[ck] = encode_diff_json(
                compute_diff_blocks(ot, nt, locale=bm.CODE_TO_LOCALE[loc])
            )
        updates.append((enc, ch, loc, src, tk))
    if updates:
        conn.executemany(
            "UPDATE changelog_entries SET diff_json = ? "
            "WHERE channel = ? AND locale = ? AND text_source = ? AND text_key = ?",
            updates,
        )


def write_static_text_tables(
    conn: sqlite3.Connection,
    versions: Iterable[bm.VersionRow],
    distinct_texts: Iterable[bm.DistinctTextRow],
    version_spans: PreparedVersionSpans,
) -> None:
    _insert_rows(conn, "versions", map(_astuple, versions))
    conn.execute("PRAGMA ignore_check_constraints = ON")
    try:
        _insert_rows(conn, "version_spans", version_spans.span_rows, bulk=True)
        _insert_rows(
            conn,
            "distinct_texts",
            _iter_distinct_text_rows(distinct_texts, version_spans.span_id_by_mask),
            bulk=True,
        )
    finally:
        conn.execute("PRAGMA ignore_check_constraints = OFF")


def write_text_tables(
    conn: sqlite3.Connection,
    *,
    versions: Iterable[bm.VersionRow],
    distinct_texts: Iterable[bm.DistinctTextRow],
    text_records: Iterable[bm.TextRecordRow] = (),
    readable_titles: Iterable[bm.ReadableTitleRow],
    excel_files: Iterable[bm.ExcelFileRow] = (),
    excel_refs: Iterable[bm.ExcelRefRow] = (),
    changelog_entries: Iterable[bm.ChangelogEntryRow],
    excel_file_contents: Iterable[bm.ExcelFileContentRow] = (),
    excel_diffs: Iterable[bm.ExcelDiffRow] = (),
    dialogue_result: _DialogueInput = None,
    populate_ref_kinds: bool | None = None,
    prepared: PreparedTextWriteData | None = None,
    static_written: bool = False,
    in_transaction: bool = False,
) -> None:
    ver_seq = versions if isinstance(versions, Sequence) else list(versions)
    dt_seq = distinct_texts if isinstance(distinct_texts, Sequence) else list(distinct_texts)
    prep = prepared or prepare_text_write_data(
        versions=ver_seq,
        distinct_texts=dt_seq,
        text_records=text_records,
        excel_files=excel_files,
        excel_refs=excel_refs,
        excel_file_contents=excel_file_contents,
        excel_diffs=excel_diffs,
        dialogue_result=dialogue_result,
        populate_ref_kinds=populate_ref_kinds,
    )
    loc_c, src_c = bm.LOCALE_TO_CODE, bm.TEXT_SOURCE_TO_CODE
    with contextlib.nullcontext() if in_transaction else sqlite_transaction(conn):
        if not static_written:
            write_static_text_tables(conn, ver_seq, dt_seq, prep.version_spans)
        conn.execute("PRAGMA ignore_check_constraints = ON")
        try:
            lg, sg, spg = (
                loc_c.__getitem__,
                src_c.__getitem__,
                prep.version_spans.span_id_by_mask.__getitem__,
            )
            rec_rows = (
                (r.doc_id, lg(r.locale), sg(r.text_source), r.text_key, spg(r.version_mask), meta)
                for r, meta in zip(prep.ordered_records, prep.record_metas, strict=True)
            )
            _insert_rows(conn, "text_records", rec_rows, bulk=True)
        finally:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
        prep.ordered_records.clear()
        del prep.record_metas[:]
        prep.version_spans.span_rows.clear()
        prep.version_spans.span_id_by_mask.clear()
        prep.version_spans.span_meta_by_id.clear()
        for tbl, rows, bulk in (
            ("excel_files", prep.excel_file_tuples, False),
            ("text_excel_refs", prep.ref_tuples, True),
            ("excel_file_contents", prep.content_tuples, False),
            ("excel_changelogs", prep.diff_tuples, False),
        ):
            _insert_rows(conn, tbl, rows, bulk=bulk)
            rows.clear()
        rt_rows = (
            (r.text_key, loc_c[r.locale], r.title_rel, r.title_beta, r.in_rel, r.in_beta)
            for r in sorted(readable_titles, key=lambda x: (x.text_key, loc_c[x.locale]))
        )
        _insert_rows(conn, "readable_titles", rt_rows)
        ord_cl = sorted(
            changelog_entries,
            key=lambda x: (x.channel, loc_c[x.locale], src_c[x.text_source], x.text_key),
        )
        cl_rows = (
            (e.channel, loc_c[e.locale], src_c[e.text_source], *_astuple(e)[3:]) for e in ord_cl
        )
        _insert_rows(conn, "changelog_entries", cl_rows, bulk=True)
        if any(
            e.change_kind == "modified" and not e.diff_json and e.old_doc_id is not None
            for e in ord_cl
        ):
            _backfill_changelog_diffs(conn)


def _merge_speakers(
    by_ch: Mapping[Channel, dm.DialogueBuildResult],
) -> tuple[list[_SqlRow], dict[Channel, dict[int, int]]]:
    encode = _JSON_ENCODER.encode
    per_key: dict[tuple[str, str], dict[Channel, dm.SpeakerRecord]] = {}
    for ch in CHANNELS:
        if (res := by_ch.get(ch)) is not None:
            for spk in sorted(res.speakers, key=attrgetter("speaker_id", "name_chs", "name_en")):
                per_key.setdefault((spk.name_chs, spk.name_en), {})[ch] = spk
    rows: list[_SqlRow] = []
    smaps: dict[Channel, dict[int, int]] = {ch: {} for ch in by_ch}
    for uid, (key, entry) in enumerate(per_key.items(), start=1):
        pair = (entry.get("REL"), entry.get("BETA"))
        for ch, spk in zip(CHANNELS, pair, strict=True):
            if spk is not None:
                smaps[ch][spk.speaker_id] = uid
        cnts = [
            getattr(s, a) if s else 0
            for a in ("line_count", "override_line_count", "title_line_count")
            for s in pair
        ]
        flags = [int(bool(cnts[i] or cnts[i + 2] or cnts[i + 4])) for i in (0, 1)]
        jsons = [
            encode(getattr(s, a)).decode() if s else "[]"
            for a in ("talk_role_types", "talk_role_ids")
            for s in pair
        ]
        rows.append((uid, *_norm_pair(*key), *flags, *jsons, *cnts))
    return rows, smaps


def _line_payload(ln: dm.DialogueLineRecord, smap: Mapping[int, int]) -> _LinePayload:
    return (
        ln.collection_id,
        ln.seq_idx,
        ln.dialog_node_id,
        ln.text_key,
        ln.doc_id_chs,
        ln.doc_id_en,
        smap[ln.speaker_id] if ln.speaker_id is not None else None,
        smap[ln.override_speaker_id] if ln.override_speaker_id is not None else None,
        smap[ln.title_speaker_id] if ln.title_speaker_id is not None else None,
        ln.talk_role_type,
        ln.talk_role_id,
        1 if ln.is_choice else 0,
        _compact_next_json(ln.next_dialog_ids_json, ln.dialog_node_id),
    )


def _iter_voice_ref_rows(
    rel_entries: Sequence[dm.DialogueVoiceEntry],
    beta_entries: Sequence[dm.DialogueVoiceEntry] | None,
) -> Iterator[_SqlRow]:
    vkey = attrgetter("source_ns", "dialog_node_id")

    def _uniq(xs: Sequence[dm.DialogueVoiceEntry]) -> list[dm.DialogueVoiceEntry]:
        if len(xs) > 1 and any(vkey(b) <= vkey(a) for a, b in itertools.pairwise(xs)):
            d = {vkey(x): x for x in xs}
            return [d[k] for k in sorted(d)]
        return list(xs)

    def _emit(e: dm.DialogueVoiceEntry, ir: int, ib: int) -> Iterator[_SqlRow]:
        ns, nid = e.source_ns, e.dialog_node_id
        return ((ns, nid, k, r.source_file, r.gender, ir, ib) for k, r in enumerate(e.refs))

    rel_list = _uniq(rel_entries)
    if beta_entries is None:
        for e in rel_list:
            yield from _emit(e, 1, 0)
        return
    beta_list, i, j = _uniq(beta_entries), 0, 0
    nr, nb = len(rel_list), len(beta_list)
    while i < nr or j < nb:
        rk, bk = vkey(rel_list[i]) if i < nr else None, vkey(beta_list[j]) if j < nb else None
        if bk is None or (rk is not None and rk < bk):
            yield from _emit(rel_list[i], 1, 1)
            i += 1
        elif rk is None or bk < rk:
            yield from _emit(beta_list[j], 0, 1)
            j += 1
        else:
            re_e, be_e, i, j = rel_list[i], beta_list[j], i + 1, j + 1
            if re_e.refs == be_e.refs:
                yield from _emit(re_e, 1, 1)
            else:
                rs, bs = set(re_e.refs), set(be_e.refs)
                ns, nid = re_e.source_ns, re_e.dialog_node_id
                for k, r in enumerate(dict.fromkeys((*be_e.refs, *re_e.refs))):
                    yield (ns, nid, k, r.source_file, r.gender, int(r in rs), int(r in bs))


def prepare_dialogue_write_data(dialogue: _DialogueInput) -> PreparedDialogueWriteData | None:
    by_ch = normalize_dialogue_input(dialogue)
    if not by_ch:
        return None
    speaker_rows, smaps = _merge_speakers(by_ch)
    u_convs: list[tuple[int, _ConvHeader, int]] = []
    c_beta, l_beta = bytearray(), bytearray()
    u_lines: list[tuple[int, int, _LinePayload, int]] = []
    rel_idx: dict[str, tuple[int, _ConvHeader, int, int]] = {}
    remapped_cl: dict[Channel, list[dm.DialogueChangelogLineRecord]] = {}

    for ch in CHANNELS:
        if (res := by_ch.get(ch)) is None:
            continue
        smap, cl_map = smaps[ch], {e.line_id: e for e in res.changelog_lines}
        cl_out: list[dm.DialogueChangelogLineRecord] = []
        by_conv: dict[int, list[dm.DialogueLineRecord]] = defaultdict(list)
        for ln in res.dialogue_lines:
            by_conv[ln.conversation_id].append(ln)
        for c in res.conversations:
            t = _astuple(c)
            hdr = cast("_ConvHeader", (*t[1:5], *t[6:8], *t[9:16]))
            lines = by_conv.get(c.conversation_id, ())
            if (
                ch == "BETA"
                and (rm := rel_idx.get(c.conv_key)) is not None
                and rm[1] == hdr
                and (rm[3] - rm[2]) == len(lines)
                and all(
                    _line_payload(ln, smap) == u_lines[rm[2] + i][2] for i, ln in enumerate(lines)
                )
            ):
                rcidx, _, ls, le = rm
                c_beta[rcidx] = 1
                if le > ls:
                    l_beta[ls:le] = b"\x01" * (le - ls)
                if cl_map:
                    cl_out.extend(
                        msgspec.structs.replace(e, line_id=u_lines[ls + i][0])
                        for i, ln in enumerate(lines)
                        if (e := cl_map.get(ln.line_id)) is not None
                    )
                continue
            cidx, ls, in_r, in_b = len(u_convs), len(u_lines), int(ch == "REL"), int(ch == "BETA")
            cid = cidx + 1
            u_convs.append((cid, hdr, in_r))
            c_beta.append(in_b)
            for ln in lines:
                lid = len(u_lines) + 1
                u_lines.append((lid, cid, _line_payload(ln, smap), in_r))
                l_beta.append(in_b)
                if cl_map and (e := cl_map.get(ln.line_id)) is not None:
                    cl_out.append(msgspec.structs.replace(e, line_id=lid))
            if ch == "REL":
                rel_idx[c.conv_key] = (cidx, hdr, ls, len(u_lines))
        cl_out.sort(key=attrgetter("line_id"))
        remapped_cl[ch] = cl_out

    rt_counts = Counter(p[9] for _, _, p, _ in u_lines if p[9] is not None)
    role_ids = {
        n: i for i, (n, _) in enumerate(sorted(rt_counts.items(), key=lambda x: (-x[1], x[0])))
    }
    return PreparedDialogueWriteData(
        by_ch, speaker_rows, smaps, u_convs, c_beta, u_lines, l_beta, remapped_cl, role_ids
    )


def write_dialogue_tables(
    conn: sqlite3.Connection,
    dialogue: Mapping[Channel, dm.DialogueBuildResult] | dm.DialogueBuildResult,
    *,
    prepared: PreparedDialogueWriteData | None = None,
) -> None:
    prep = prepared if prepared is not None else prepare_dialogue_write_data(dialogue)
    if prep is None:
        return
    by_ch = prep.by_channel
    channels: tuple[Channel, ...] = tuple(ch for ch in ("BETA", "REL") if ch in by_ch)
    role_get = prep.role_type_ids.__getitem__

    def _ins(tbl: str, rows: Iterable[_SqlRow], *, bulk: bool = False) -> None:
        _insert_rows(conn, tbl, rows, bulk=bulk)

    with sqlite_transaction(conn):
        _ins("speakers", prep.speaker_rows)
        act_rows = (
            (ch, a.activity_id, *_norm_pair(a.name_chs, a.name_en), int(a.is_new))
            for ch in channels
            for a in sorted(by_ch[ch].activities, key=attrgetter("activity_id"))
        )
        _ins("activities", act_rows)
        ch_rows = (
            (
                ch,
                *t[:4],
                *_norm_pair(c.image_title_chs, c.image_title_en),
                *_norm_pair(c.num_chs, c.num_en),
                *_norm_pair(c.title_chs, c.title_en),
                *t[10:],
            )
            for ch in channels
            for c in sorted(by_ch[ch].chapters, key=attrgetter("chapter_id"))
            for t in (_astuple(c),)
        )
        _ins("chapters", ch_rows)
        col_rows = (
            (ch, *t[:5], *_norm_pair(c.title_chs, c.title_en), *t[7:])
            for ch in channels
            for c in sorted(by_ch[ch].collections, key=attrgetter("collection_id"))
            for t in (_astuple(c),)
        )
        _ins("dialogue_collections", col_rows)
        for tbl, attr, fields, bulk in _PLAIN_DLG_TABLES:
            key, src_attr = attrgetter(*fields), attr or tbl
            rows = (
                (ch, *_astuple(x))
                for ch in channels
                for x in sorted(getattr(by_ch[ch], src_attr), key=key)
            )
            _ins(tbl, rows, bulk=bulk)
        conv_rows = (
            (cid, *h[:8], ir, ib, *h[8:])
            for (cid, h, ir), ib in zip(prep.unified_convs, prep.conv_in_beta, strict=True)
        )
        _ins("conversations", conv_rows, bulk=True)
        _ins("talk_role_types", ((i, n) for n, i in prep.role_type_ids.items()))
        line_rows = (
            (lid, cid, *p[:9], role_get(p[9]) if p[9] is not None else None, *p[10:], ir, ib)
            for (lid, cid, p, ir), ib in zip(prep.unified_lines, prep.line_in_beta, strict=True)
        )
        _ins("dialogue_lines", line_rows, bulk=True)
        cl_rows = (
            (ch, *_astuple(e)) for ch in channels for e in prep.remapped_changelog_lines.get(ch, ())
        )
        _ins("dialogue_changelog_lines", cl_rows, bulk=True)
        for tbl, attr, bulk in (
            ("collection_speaker_counts", "collection_speaker_counts", True),
            ("dialogue_changelog_speakers", "changelog_speakers", False),
        ):
            m_rows: list[_SqlRow] = []
            for ch in channels:
                smap = prep.speaker_maps[ch]
                per_ch = [
                    (
                        ch,
                        x.collection_id,
                        smap[x.speaker_id],
                        *_astuple(x)[2:-2],
                        _remap_variants(x.override_variants, smap),
                        _remap_variants(x.title_variants, smap),
                    )
                    for x in cast("Sequence[_SpkMetric]", getattr(by_ch[ch], attr))
                ]
                per_ch.sort(key=lambda r: (r[1], r[2]))
                m_rows.extend(per_ch)
            _ins(tbl, m_rows, bulk=bulk)
        rel_r, beta_r = by_ch.get("REL"), by_ch.get("BETA")
        v_rows = _iter_voice_ref_rows(
            rel_r.voice_entries if rel_r else (), beta_r.voice_entries if beta_r else None
        )
        _ins("dialogue_voice_refs", v_rows, bulk=True)
        redacted_talks: list[_SqlRow] = []
        redacted_lines: list[_SqlRow] = []
        for ch in channels:
            if (res := by_ch[ch]).redacted_talks:
                id_map: dict[int, int] = {}
                for t in sorted(res.redacted_talks, key=attrgetter("collection_id", "seq_idx")):
                    id_map[t.redacted_talk_id] = gid = len(redacted_talks) + 1
                    redacted_talks.append((gid, ch, *_astuple(t)[1:]))
                for ln in sorted(
                    res.redacted_lines, key=lambda x: (id_map[x.redacted_talk_id], x.seq_idx)
                ):
                    lt = _astuple(ln)
                    cn = _compact_next_json(ln.next_dialog_ids_json, ln.dialog_node_id)
                    redacted_lines.append((id_map[ln.redacted_talk_id], *lt[1:5], cn, *lt[6:]))
        if redacted_talks:
            _ins("redacted_talks", redacted_talks)
            _ins("redacted_lines", redacted_lines, bulk=True)


_PFS: Final = "temp._prune_file_stats"
_PRUNE_SQL: Final[tuple[str, ...]] = (
    "DELETE FROM text_excel_refs WHERE in_rel = 0 AND in_beta = 0",
    f"DROP TABLE IF EXISTS {_PFS}",
    """CREATE TEMP TABLE _prune_file_stats AS SELECT file_id, MAX(in_rel) AS in_rel,
    MAX(in_beta) AS in_beta, SUM(in_rel) AS hash_count_rel, SUM(in_beta) AS hash_count_beta
    FROM text_excel_refs GROUP BY file_id""",
    "DELETE FROM excel_changelogs WHERE "
    + " OR ".join(
        f"(channel = '{ch}' AND filename IN (SELECT ef.filename FROM excel_files ef "
        f"LEFT JOIN {_PFS} s ON s.file_id = ef.file_id "
        f"WHERE ef.{col} = 1 AND (s.file_id IS NULL OR s.{col} = 0)))"
        for ch, col in (("REL", "in_rel"), ("BETA", "in_beta"))
    ),
    f"""DELETE FROM excel_file_contents WHERE NOT EXISTS (
    SELECT 1 FROM {_PFS} s WHERE s.file_id = excel_file_contents.file_id AND
    ((excel_file_contents.channel = 'REL' AND s.in_rel = 1)
    OR (excel_file_contents.channel = 'BETA' AND s.in_beta = 1)))""",
    f"DELETE FROM excel_files WHERE file_id NOT IN (SELECT file_id FROM {_PFS})",
    "UPDATE excel_files SET in_rel = s.in_rel, in_beta = s.in_beta, "
    "hash_count_rel = s.hash_count_rel, hash_count_beta = s.hash_count_beta, "
    + ", ".join(
        f"{m}_{s} = CASE WHEN s.in_{s} = 1 THEN excel_files.{m}_{s} ELSE 0 END"
        for m in ("line_count", "record_count", "byte_size")
        for s in ("rel", "beta")
    )
    + f" FROM {_PFS} AS s WHERE excel_files.file_id = s.file_id",
    f"DROP TABLE {_PFS}",
)


def _ref_kind_case_sql(s: str, bit: int) -> str:
    return (
        f"CASE WHEN text_source = {bm.TEXT_SOURCE_TEXTMAP} AND (meta & {bit}) != 0 THEN CASE "
        f"WHEN EXISTS (SELECT 1 FROM dialogue_lines dl WHERE dl.text_key = text_records.text_key "
        f"AND dl.in_{s} = 1 AND ("
        f"(text_records.locale = {bm.LOCALE_CHS} AND dl.doc_id_chs = text_records.doc_id) OR "
        f"(text_records.locale = {bm.LOCALE_EN} AND dl.doc_id_en = text_records.doc_id))) "
        f"THEN {bm.REF_KIND_DIALOGUE} "
        f"WHEN EXISTS (SELECT 1 FROM text_excel_refs er WHERE er.text_key = text_records.text_key "
        f"AND er.in_{s} = 1) THEN {bm.REF_KIND_EXCEL} "
        f"ELSE {bm.REF_KIND_NONE} END ELSE {bm.REF_KIND_OTHER} END"
    )


_REL_RK_SQL: Final = (
    f"({_ref_kind_case_sql('rel', bm.REC_META_IN_LATEST_REL)}) << {bm.REC_META_REF_KIND_REL_SHIFT}"
)
_BETA_RK_SQL: Final = (
    f"({_ref_kind_case_sql('beta', bm.REC_META_IN_LATEST_BETA)}) "
    f"<< {bm.REC_META_REF_KIND_BETA_SHIFT}"
)
_BACKFILL_REF_KINDS_SQL: Final = (
    f"UPDATE text_records SET meta = (meta & ~{bm.REC_META_REF_KINDS_MASK}) "
    f"| ({_REL_RK_SQL}) | ({_BETA_RK_SQL}) "
    f"WHERE text_source = {bm.TEXT_SOURCE_TEXTMAP} "
    f"AND (meta & {bm.REC_META_IN_LATEST_REL | bm.REC_META_IN_LATEST_BETA}) != 0"
)


def prune_dialogue_excel_overlap(conn: sqlite3.Connection) -> tuple[int, int]:
    if conn.execute("SELECT 1 FROM dialogue_lines LIMIT 1").fetchone() is not None:
        with sqlite_transaction(conn):
            updated = sum(
                conn.execute(
                    f"UPDATE text_excel_refs SET in_{s} = 0, first_line_{s} = 0, "
                    f"match_count_{s} = 0 WHERE in_{s} = 1 AND text_key IN "
                    f"(SELECT DISTINCT text_key FROM dialogue_lines WHERE in_{s} = 1)"
                ).rowcount
                for s in ("rel", "beta")
            )
            if updated:
                for sql in _PRUNE_SQL:
                    conn.execute(sql)
    cnts = conn.execute(
        "SELECT (SELECT COUNT(*) FROM excel_files), (SELECT COUNT(*) FROM text_excel_refs)"
    ).fetchone()
    return (int(cnts[0]), int(cnts[1])) if cnts else (0, 0)


def finalize_sqlite(
    conn: sqlite3.Connection,
    tmp_path: Path,
    target_path: Path,
    *,
    prune_overlap: bool = True,
    ref_kinds_populated: bool = False,
    threads: int | None = None,
) -> Path:
    if threads is not None and threads < 0:
        raise ValueError("threads must be >= 0")
    try:
        t = resolve_build_concurrency().sqlite_threads if threads is None else min(8, threads)
        high_mem = (mem := detect_memory_bytes()) is not None and mem >= (16 << 30)
        tm = "temp_store = MEMORY" if high_mem else "temp_store = FILE"
        c1, c2 = (-1_048_576, -524_288) if high_mem else (-8_192, -8_192)
        _set_pragmas(conn, "mmap_size = 1073741824", tm, f"cache_size = {c1}", f"threads = {t}")
        conn.execute(INDEXES_DDL[0])
        if not high_mem:
            _set_pragmas(conn, "temp_store = MEMORY", "cache_size = -1048576")
        for ddl in INDEXES_DDL[1:]:
            conn.execute(ddl)
        if prune_overlap:
            prune_dialogue_excel_overlap(conn)
        if not ref_kinds_populated:
            with sqlite_transaction(conn):
                conn.execute(_BACKFILL_REF_KINDS_SQL)
        if fk_err := conn.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError(f"SQLite foreign key integrity check failed: {fk_err[:5]}")
        _set_pragmas(conn, "journal_mode = OFF", tm, f"cache_size = {c2}", "mmap_size = 0")
        if not high_mem:
            conn.execute("PRAGMA shrink_memory")
        for stmt in ("VACUUM", "PRAGMA mmap_size = 1073741824", "ANALYZE"):
            conn.execute(stmt)
        conn.close()
        tmp_path.replace(target_path)
        return target_path
    except BaseException:
        conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
